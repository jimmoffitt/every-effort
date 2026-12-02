"""
src/process_data.py — Data transformation and aggregation layer.

process_activities() is the main entry point: it converts the raw Strava
activity list to a DataFrame, adds derived columns (distance_miles,
elevation_feet, final_type, year), and applies custom categorization for
equity-marker activity names (SBEq, HEq, GEq, SEq). Aggregation helpers
— aggregate_by_year/month/iso_week, aggregate_ski_by_season,
aggregate_swim_by_year/month, aggregate_equity_by_year/month —
are called directly by app.py tab renderers to feed chart data.
compute_period_stats() powers the Wrapped and Export tabs with totals,
streaks, and fun-fact calculations over any arbitrary filtered slice.
"""
import re
import pandas as pd
from datetime import date, timedelta

def process_activities(activities_list):
    """
    Converts raw Strava list to a DataFrame and applies custom cleaning logic.
    """
    if not activities_list:
        print("Warning: No activities to process.")
        return pd.DataFrame()

    # 1. Basic conversion
    df = pd.DataFrame(activities_list)
    
    # 2. Date parsing — normalize to tz-naive so all comparisons are consistent.
    # Strava stores start_date_local with a Z suffix (UTC-equivalent) even though
    # the value represents local time. Stripping tz info here means every caller
    # can compare dates without tz-aware/tz-naive mismatches.
    df['start_date_local'] = (
        pd.to_datetime(df['start_date_local'], utc=True).dt.tz_convert(None)
    )
    df['year'] = df['start_date_local'].dt.year
    
    # 3. Unit Conversion & Defaults
    # Distance: Meters -> Miles (1 meter = 0.000621371 miles)
    df['distance_miles'] = df['distance'] * 0.000621371
    # Elevation: Meters -> Feet (1 meter = 3.28084 feet)
    df['elevation_feet'] = df['total_elevation_gain'] * 3.28084
    
    # Ensure gear_id exists (fill with None if missing)
    if 'gear_id' not in df.columns:
        df['gear_id'] = None
    else:
        # Newer pandas materializes JSON nulls as NaN — a *truthy* float that
        # breaks the string sort and session-state keys in the gear filter UI.
        # Normalize to None so downstream code sees one consistent null.
        df['gear_id'] = df['gear_id'].astype(object).where(df['gear_id'].notna(), None)

    # 4. Apply Custom Categorization Logic
    df['final_type'] = df.apply(_determine_activity_type, axis=1)
    
    return df

def _determine_activity_type(row):
    """Final activity type — just the Strava type.

    Equity-marker activities (SBEq, HEq, GEq, SEq, …) used to be reclassified
    into real sports here; that is now handled generically by
    reconcile_equity_declarations, so the type is taken straight from Strava.
    """
    return row.get('type', 'Unknown')

def aggregate_by_year(bike_df):
    """
    Returns a DataFrame with one row per year: year, miles, km, hours, count.
    """
    bike_df = bike_df.copy()
    bike_df['km'] = bike_df['distance'] / 1000.0
    bike_df['hours'] = bike_df['moving_time'] / 3600.0
    agg = (
        bike_df.groupby('year')
        .agg(
            miles=('distance_miles', 'sum'),
            km=('km', 'sum'),
            hours=('hours', 'sum'),
            count=('id', 'count'),
        )
        .reset_index()
        .sort_values('year')
    )
    return agg


def aggregate_by_month(df, year, month, value_col='distance_miles'):
    """
    Returns a DataFrame with one row per day-of-month for the given year/month,
    summing ``value_col`` (bike/snow/swim all share this — just point it at
    distance_miles, elevation_feet, or distance). Missing days filled with 0s.
    Columns: day, value, hours, count.
    """
    import calendar
    df = df.copy()
    df['hours'] = df['moving_time'] / 3600.0
    df['day'] = df['start_date_local'].dt.day

    mask = (df['start_date_local'].dt.year == year) & (df['start_date_local'].dt.month == month)
    filtered = df[mask]

    agg = (
        filtered.groupby('day')
        .agg(
            value=(value_col, 'sum'),
            hours=('hours', 'sum'),
            count=('id', 'count'),
        )
        .reset_index()
    )

    # Left-join to all days in the month so missing days show 0
    num_days = calendar.monthrange(year, month)[1]
    all_days = pd.DataFrame({'day': range(1, num_days + 1)})
    result = all_days.merge(agg, on='day', how='left').fillna(0)
    result['day'] = result['day'].astype(int)
    return result


def aggregate_by_iso_week(df, iso_year, iso_week, value_col='distance_miles'):
    """
    Returns a DataFrame with one row per weekday (Mon–Sun) for the given ISO
    week, summing ``value_col``. Missing days are filled with 0s.
    Columns: weekday, day_label, value, hours, count.
    """
    df = df.copy()
    df['hours'] = df['moving_time'] / 3600.0

    # Compute Monday of the target ISO week
    monday = date.fromisocalendar(iso_year, iso_week, 1)
    sunday = monday + timedelta(days=6)

    # Use .dt.date for comparison (start_date_local may be tz-aware)
    dates = df['start_date_local'].dt.date
    mask = (dates >= monday) & (dates <= sunday)
    filtered = df[mask].copy()

    # Weekday: 0=Mon, 6=Sun
    filtered['weekday'] = filtered['start_date_local'].dt.weekday

    agg = (
        filtered.groupby('weekday')
        .agg(
            value=(value_col, 'sum'),
            hours=('hours', 'sum'),
            count=('id', 'count'),
        )
        .reset_index()
    )

    day_labels = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
    all_days = pd.DataFrame({'weekday': range(7), 'day_label': day_labels})
    result = all_days.merge(agg, on='weekday', how='left').fillna(0)
    result['weekday'] = result['weekday'].astype(int)
    return result


def get_period_stats(df, year, month=None, iso_week=None, value_col='distance_miles'):
    """
    Returns scalar summary dict for a period: {value, hours, count}.
    Pass month for month-mode, iso_week for week-mode.
    """
    df = df.copy()
    df['hours'] = df['moving_time'] / 3600.0

    if iso_week is not None:
        monday = date.fromisocalendar(year, iso_week, 1)
        sunday = monday + timedelta(days=6)
        dates = df['start_date_local'].dt.date
        mask = (dates >= monday) & (dates <= sunday)
    elif month is not None:
        mask = (df['start_date_local'].dt.year == year) & (df['start_date_local'].dt.month == month)
    else:
        mask = df['start_date_local'].dt.year == year

    filtered = df[mask]
    return {
        'value': filtered[value_col].sum(),
        'hours': filtered['hours'].sum(),
        'count': len(filtered),
    }


def compute_wrapped_stats(df, year):
    """
    Returns a comprehensive dict of Wrapped-style stats for the given year.
    All stats are derived from the processed activity DataFrame.
    """
    import calendar as cal

    y_df = df[df['year'] == year].copy()
    p_df = df[df['year'] == year - 1].copy()

    if y_df.empty:
        return {}

    def _totals(d):
        return {
            'activities': len(d),
            'miles':      d['distance_miles'].sum(),
            'km':         (d['distance'] / 1000).sum(),
            'hours':      d['moving_time'].sum() / 3600,
            'vert_ft':    d['elevation_feet'].sum(),
        }

    curr = _totals(y_df)
    prev = _totals(p_df)

    # --- Monthly breakdown (all 12 months, fill 0s) ---
    y_df['month'] = y_df['start_date_local'].dt.month
    all_months = pd.DataFrame({
        'month': range(1, 13),
        'month_name': [cal.month_abbr[m] for m in range(1, 13)],
    })
    monthly_agg = (
        y_df.groupby('month')
        .agg(
            activities=('id', 'count'),
            miles=('distance_miles', 'sum'),
            km=('distance', lambda x: x.sum() / 1000),
            hours=('moving_time', lambda x: x.sum() / 3600),
        )
        .reset_index()
    )
    monthly = all_months.merge(monthly_agg, on='month', how='left').fillna(0)
    monthly['month'] = monthly['month'].astype(int)

    # --- Sport breakdown ---
    sport = (
        y_df.groupby('final_type')
        .agg(
            activities=('id', 'count'),
            miles=('distance_miles', 'sum'),
            km=('distance', lambda x: x.sum() / 1000),
            hours=('moving_time', lambda x: x.sum() / 3600),
            vert_ft=('elevation_feet', 'sum'),
        )
        .reset_index()
        .sort_values('activities', ascending=False)
    )

    # --- Biggest week ---
    iso = y_df['start_date_local'].dt.isocalendar()
    y_df['iso_year'] = iso['year'].values
    y_df['iso_week'] = iso['week'].values
    weekly = y_df.groupby(['iso_year', 'iso_week'])['distance_miles'].sum()
    if not weekly.empty:
        bw_idx = weekly.idxmax()
        biggest_week = {'miles': weekly.max(), 'label': f"Week {bw_idx[1]}, {bw_idx[0]}"}
    else:
        biggest_week = {'miles': 0, 'label': 'N/A'}

    # --- Longest single activity ---
    la_row = y_df.loc[y_df['distance_miles'].idxmax()]
    longest_activity = {
        'name':  la_row['name'],
        'date':  la_row['start_date_local'].date(),
        'miles': la_row['distance_miles'],
        'type':  la_row['final_type'],
    }

    # --- Most elevation in a single day ---
    y_df['date'] = y_df['start_date_local'].dt.date
    daily_vert = y_df.groupby('date')['elevation_feet'].sum()
    bv_date = daily_vert.idxmax()
    best_vert_day = {'date': bv_date, 'vert_ft': daily_vert.max()}

    # --- Social ---
    total_kudos = int(y_df['kudos_count'].sum()) if 'kudos_count' in y_df.columns else 0
    most_kudoed = None
    if 'kudos_count' in y_df.columns and not y_df.empty:
        mk_row = y_df.loc[y_df['kudos_count'].idxmax()]
        most_kudoed = {
            'name':  mk_row['name'],
            'date':  mk_row['start_date_local'].date(),
            'kudos': int(mk_row['kudos_count']),
        }
    group_rides = int((y_df['athlete_count'] > 1).sum()) if 'athlete_count' in y_df.columns else 0

    # --- Achievements ---
    total_prs          = int(y_df['pr_count'].sum())          if 'pr_count'          in y_df.columns else 0
    total_achievements = int(y_df['achievement_count'].sum()) if 'achievement_count' in y_df.columns else 0

    # --- Longest streak (consecutive active days) ---
    dates = sorted(y_df['date'].unique())
    max_streak = cur_streak = (1 if dates else 0)
    for i in range(1, len(dates)):
        if (dates[i] - dates[i - 1]).days == 1:
            cur_streak += 1
            max_streak = max(max_streak, cur_streak)
        else:
            cur_streak = 1

    # --- Fun facts ---
    fun_facts = {
        'everests':   curr['vert_ft'] / 29032,   # Everest = 29,032 ft
        'earth_pct':  curr['miles'] / 24901 * 100,  # Earth circumference
        'days_moving': curr['hours'] / 24,
    }

    return {
        'year':            year,
        'totals':          curr,
        'prior_totals':    prev,
        'monthly':         monthly,
        'sport_breakdown': sport,
        'biggest_week':    biggest_week,
        'longest_activity': longest_activity,
        'best_vert_day':   best_vert_day,
        'kudos':           {'total': total_kudos, 'most_kudoed': most_kudoed},
        'group_rides':     group_rides,
        'achievements':    {'prs': total_prs, 'total': total_achievements},
        'longest_streak':  max_streak,
        'fun_facts':       fun_facts,
    }


def aggregate_swim_by_year(swim_df):
    """Returns DataFrame[year, swims, meters, yards, hours, avg_meters] sorted ascending."""
    swim_df = swim_df.copy()
    swim_df['hours'] = swim_df['moving_time'] / 3600.0
    agg = (
        swim_df.groupby('year')
        .agg(
            swims=('id', 'count'),
            meters=('distance', 'sum'),
            hours=('hours', 'sum'),
        )
        .reset_index()
        .sort_values('year')
    )
    agg['yards']      = agg['meters'] * 1.09361
    agg['avg_meters'] = agg['meters'] / agg['swims']
    return agg


def aggregate_swim_by_month(swim_df, year=None):
    """
    Returns DataFrame with one row per month (1–12) for the given year, or
    summed across every year when year is None (the all-time monthly
    pattern — which calendar months this athlete actually swims in).
    Columns: month, month_name, swims, meters, yards, hours.
    Missing months filled with 0.
    """
    import calendar as cal
    swim_df = swim_df.copy()
    swim_df['hours'] = swim_df['moving_time'] / 3600.0
    swim_df['month'] = swim_df['start_date_local'].dt.month

    mask = swim_df['start_date_local'].dt.year == year if year is not None else pd.Series(True, index=swim_df.index)
    agg = (
        swim_df[mask].groupby('month')
        .agg(
            swims=('id', 'count'),
            meters=('distance', 'sum'),
            hours=('hours', 'sum'),
        )
        .reset_index()
    )
    all_months = pd.DataFrame({
        'month':      range(1, 13),
        'month_name': [cal.month_abbr[m] for m in range(1, 13)],
    })
    result = all_months.merge(agg, on='month', how='left').fillna(0)
    result['month'] = result['month'].astype(int)
    result['yards'] = result['meters'] * 1.09361
    return result


def get_swim_log(swim_df, year):
    """
    Returns a DataFrame of individual swims for the given year, sorted newest first.
    Includes pace in seconds per 100m (and per 100yd).
    """
    swim_df = swim_df.copy()
    year_df = swim_df[swim_df['year'] == year].copy()
    if year_df.empty:
        return pd.DataFrame()

    year_df['yards'] = year_df['distance'] * 1.09361
    year_df['hours'] = year_df['moving_time'] / 3600.0

    def _pace_sec(row):
        spd = row.get('average_speed', 0)
        if spd and spd > 0:
            return 100.0 / spd      # seconds per 100m
        elif row['distance'] > 0 and row['moving_time'] > 0:
            return (row['moving_time'] / row['distance']) * 100
        return None

    year_df['pace_per_100m'] = year_df.apply(_pace_sec, axis=1)
    year_df['pace_per_100yd'] = year_df['pace_per_100m'].apply(
        lambda p: p * 0.9144 if p else None  # 100m pace × 0.9144 = 100yd pace
    )
    year_df = year_df.rename(columns={'distance': 'meters'})
    return (
        year_df[['start_date_local', 'name', 'meters', 'yards',
                  'moving_time', 'hours', 'pace_per_100m', 'pace_per_100yd']]
        .sort_values('start_date_local', ascending=False)
        .reset_index(drop=True)
    )


def _ski_season_key(dt):
    """Returns the start year of the ski season for a datetime. Oct-Dec → same year; Jan-Sep → prior year."""
    return dt.year if dt.month >= 10 else dt.year - 1


def aggregate_ski_by_season(ski_df):
    """
    Returns a DataFrame with one row per ski season.
    Columns: season_key, season_label, days, sessions, vert_ft, distance_miles, hours,
             max_vert_day, avg_vert_day.
    """
    ski_df = ski_df.copy()
    ski_df['season_key'] = ski_df['start_date_local'].apply(_ski_season_key)
    ski_df['date'] = ski_df['start_date_local'].dt.date
    ski_df['hours'] = ski_df['moving_time'] / 3600.0

    # Max single-day vert per season
    daily_vert = ski_df.groupby(['season_key', 'date'])['elevation_feet'].sum().reset_index()
    season_max = daily_vert.groupby('season_key')['elevation_feet'].max().rename('max_vert_day')

    agg = (
        ski_df.groupby('season_key')
        .agg(
            days=('date', 'nunique'),
            sessions=('id', 'count'),
            vert_ft=('elevation_feet', 'sum'),
            distance_miles=('distance_miles', 'sum'),
            hours=('hours', 'sum'),
        )
        .reset_index()
        .sort_values('season_key')
    )
    agg = agg.merge(season_max, on='season_key', how='left')
    agg['avg_vert_day'] = agg.apply(
        lambda r: r['vert_ft'] / r['days'] if r['days'] > 0 else 0, axis=1
    )
    agg['season_label'] = agg['season_key'].apply(lambda y: f"{y}-{y + 1}")
    return agg


def aggregate_ski_by_month(ski_df, year):
    """
    Returns monthly vert-ft data for all 12 months of the given calendar year.
    Columns: month, month_name, sessions, vert_ft.
    Months with no ski activity are filled with 0.
    """
    import calendar as cal
    df = ski_df.copy()
    df['month'] = df['start_date_local'].dt.month
    mask = df['start_date_local'].dt.year == year
    agg = (
        df[mask].groupby('month')
        .agg(sessions=('id', 'count'), vert_ft=('elevation_feet', 'sum'))
        .reset_index()
    )
    all_months = pd.DataFrame({
        'month':      range(1, 13),
        'month_name': [cal.month_abbr[m] for m in range(1, 13)],
    })
    result = all_months.merge(agg, on='month', how='left').fillna(0)
    result['month']    = result['month'].astype(int)
    result['sessions'] = result['sessions'].astype(int)
    return result


def aggregate_ski_season_by_month(ski_df, season_key, start_month=11, end_month=5):
    """
    Returns monthly vert-ft data for a ski season spanning two calendar years.
    season_key is the start year (e.g. 2025 = 2025-2026 season).
    Handles wrap-around: months >= start_month belong to season_key year,
    months <= end_month belong to season_key+1 year.
    Columns: month, month_name, sessions, vert_ft (in season order).
    """
    import calendar as cal
    df = ski_df.copy()
    df['_year']  = df['start_date_local'].dt.year
    df['_month'] = df['start_date_local'].dt.month

    if start_month > end_month:
        pairs = [(season_key, m) for m in range(start_month, 13)] + \
                [(season_key + 1, m) for m in range(1, end_month + 1)]
    else:
        pairs = [(season_key, m) for m in range(start_month, end_month + 1)]

    rows = []
    for y, m in pairs:
        group = df[(df['_year'] == y) & (df['_month'] == m)]
        rows.append({
            'month':      m,
            'month_name': cal.month_abbr[m],
            'sessions':   len(group),
            'vert_ft':    group['elevation_feet'].sum() if not group.empty else 0.0,
        })
    return pd.DataFrame(rows)


def aggregate_bike_by_month(bike_df, year=None):
    """
    Returns monthly distance/hours/count data for the given calendar year,
    or summed across every year when year is None (the all-time monthly
    pattern — which calendar months you actually ride in).
    Columns: month, month_name, miles, km, hours, count.
    Months with no rides filled with 0.
    """
    import calendar as cal
    df = bike_df.copy()
    df['_month'] = df['start_date_local'].dt.month
    df['hours']  = df['moving_time'] / 3600.0
    df['km']     = df['distance'] / 1000.0

    mask = df['start_date_local'].dt.year == year if year is not None else pd.Series(True, index=df.index)
    agg = (
        df[mask].groupby('_month')
        .agg(
            miles=('distance_miles', 'sum'),
            km=('km', 'sum'),
            hours=('hours', 'sum'),
            count=('id', 'count'),
        )
        .reset_index()
        .rename(columns={'_month': 'month'})
    )
    all_months = pd.DataFrame({
        'month':      range(1, 13),
        'month_name': [cal.month_abbr[m] for m in range(1, 13)],
    })
    result = all_months.merge(agg, on='month', how='left').fillna(0)
    result['month'] = result['month'].astype(int)
    result['count'] = result['count'].astype(int)
    return result


def get_ski_days_table(ski_df, season_key=None):
    """
    Returns a DataFrame with one row per calendar day, aggregated from sessions.
    Pass season_key to filter to one season; omit (or None) for all seasons.
    All-seasons result includes a 'season_label' column.
    """
    ski_df = ski_df.copy()
    ski_df['season_key'] = ski_df['start_date_local'].apply(_ski_season_key)
    ski_df['date'] = ski_df['start_date_local'].dt.date
    ski_df['hours'] = ski_df['moving_time'] / 3600.0

    all_seasons = season_key is None
    season = ski_df if all_seasons else ski_df[ski_df['season_key'] == season_key].copy()
    if season.empty:
        cols = ['date', 'activity', 'type', 'vert_ft', 'distance_mi', 'hours']
        if all_seasons:
            cols.insert(1, 'season_label')
        return pd.DataFrame(columns=cols)

    numeric = (
        season.groupby('date')
        .agg(
            season_key=('season_key', 'first'),
            vert_ft=('elevation_feet', 'sum'),
            distance_mi=('distance_miles', 'sum'),
            hours=('hours', 'sum'),
            sessions=('id', 'count'),
        )
        .reset_index()
    )

    names = season.groupby('date')['name'].apply(' + '.join).reset_index().rename(columns={'name': 'activity'})
    types = season.groupby('date')['final_type'].first().reset_index().rename(columns={'final_type': 'type'})

    result = numeric.merge(names, on='date').merge(types, on='date')

    if all_seasons:
        result['season_label'] = result['season_key'].apply(
            lambda k: f"{k}/{str(k + 1)[-2:]}"
        )
        result = result[['date', 'season_label', 'activity', 'type', 'vert_ft', 'distance_mi', 'hours']]
    else:
        result = result[['date', 'activity', 'type', 'vert_ft', 'distance_mi', 'hours', 'sessions']]

    return result.sort_values('date', ascending=False).reset_index(drop=True)


def summarize_stats(df, gear_map=None):
    """
    Aggregates data into the specific dictionary structure required by the Publish module.

    This is the legacy static-PNG pipeline's summary builder (run_pipeline.py
    -> summarize_stats -> publish_data.publish_dashboard), not what the
    interactive Streamlit app uses. Its 'Equity Analysis' section below is a
    simplified, hardcoded-rate, current-year-only calculation kept only to
    feed that one PNG table — the real, settings-driven equity system
    (configurable rates, manual declarations, multi-year) lives further down
    this file in _equity_rates / reconcile_equity_declarations /
    aggregate_equity_by_year, which is what app.py's Combined tab uses.
    """
    if df.empty: return {}
    if gear_map is None: gear_map = {}

    summary = {}

    # --- 1. Global Stats ---
    total_miles = df['distance_miles'].sum()
    total_elev = df['elevation_feet'].sum()
    min_year = df['year'].min()
    max_year = df['year'].max()
    
    summary['global_stats'] = [
        {'Metric': 'Total Distance', 'Value': f"{total_miles:,.0f} miles"},
        {'Metric': 'Total Elevation', 'Value': f"{total_elev:,.0f} ft"},
        {'Metric': 'Activities', 'Value': f"{len(df):,}"},
        {'Metric': 'Year Range', 'Value': f"{min_year} - {max_year}"}
    ]

    # --- 2. Sport Ranking ---
    # Group by final_type, sum distance, count items
    sport_stats = df.groupby('final_type').agg(
        count=('id', 'count'),
        total_dist=('distance_miles', 'sum')
    ).reset_index().sort_values('total_dist', ascending=False)
    
    ranking = []
    for _, row in sport_stats.iterrows():
        ranking.append({
            'sport': row['final_type'],
            'count': row['count'],
            'total': f"{row['total_dist']:,.1f}",
            'unit': 'mi'
        })
    summary['sport_ranking'] = ranking

    # --- 3. Bike Lifetime Miles ---
    # Filter for Rides only
    bike_df = df[df['final_type'] == 'Ride']
    # Group by gear_id
    gear_stats = bike_df.groupby('gear_id')['distance_miles'].sum().reset_index()
    
    bike_list = []
    for _, row in gear_stats.iterrows():
        g_id = row['gear_id']
        if g_id: # Ignore None
            bike_name = gear_map.get(g_id, g_id) # Use name if found, else ID
            bike_name = bike_name.encode('ascii', 'ignore').decode('ascii').strip()
            bike_list.append({
                'bike': bike_name,
                'miles': f"{row['distance_miles']:,.0f}"
            })
    summary['bike_lifetime_miles'] = sorted(bike_list, key=lambda x: float(x['miles'].replace(',','')), reverse=True)

    # --- 4. Annual Totals ---
    # We need specific columns: Bike Miles, Swim Meters, Ski Vert
    annual = []
    years = sorted(df['year'].unique())
    
    for y in years:
        y_df = df[df['year'] == y]
        
        # Calculate specific metrics
        bike_mi = y_df[y_df['final_type'] == 'Ride']['distance_miles'].sum()
        
        # Swim: Sum raw meters (not miles)
        swim_m = y_df[y_df['final_type'] == 'Swim']['distance'].sum()
        
        # Ski: Sum vertical feet (AlpineSki, BackcountrySki, NordicSki, Snowboard)
        ski_types = ['AlpineSki', 'BackcountrySki', 'NordicSki', 'Snowboard']
        ski_ft = y_df[y_df['final_type'].isin(ski_types)]['elevation_feet'].sum()
        
        annual.append({
            'year': y,
            'bike_miles': int(bike_mi),
            'swim_meters': int(swim_m),
            'ski_vert_ft': int(ski_ft)
        })
    # Sort Descending (Newest first)
    summary['annual_totals'] = sorted(annual, key=lambda x: x['year'], reverse=True)

    # --- 5. Equity Analysis (Calculations) ---
    # Legend says: Swim 100m = 1 mi; Snow 1000ft = 1 mi.
    # We look at the most recent year (or all years? Usually equity is annual).
    # Let's assume we calculate this for the CURRENT (max) year for the table.
    current_year = max_year
    cy_df = df[df['year'] == current_year]
    
    breakdown = []
    
    # Swim Eq
    swim_dist = cy_df[cy_df['final_type'] == 'Swim']['distance'].sum()
    if swim_dist > 0:
        breakdown.append({
            'source_sport': 'Swim',
            'source_val': swim_dist,
            'source_unit': 'm',
            'total_miles': swim_dist / 100.0
        })

    # Snow Eq (Ski types)
    ski_types = ['AlpineSki', 'BackcountrySki', 'NordicSki', 'Snowboard']
    ski_elev = cy_df[cy_df['final_type'].isin(ski_types)]['elevation_feet'].sum()
    if ski_elev > 0:
        breakdown.append({
            'source_sport': 'Snow Sports',
            'source_val': ski_elev,
            'source_unit': 'ft',
            'total_miles': ski_elev / 1000.0
        })

    # Gardening/Hiking: counted 1:1 (their raw distance_miles *is* the equity
    # total) rather than converted through a rate like swim/ski above. This
    # predates the general equity-declaration system and only ever matched
    # a 'final_type' of literally 'Hiking' or 'Gardening', which Strava
    # doesn't emit — effectively dead in practice, kept as-is since this
    # whole function is legacy (see its docstring).
    for specialized in ['Hiking', 'Gardening']:
        spec_dist = cy_df[cy_df['final_type'] == specialized]['distance_miles'].sum()
        if spec_dist > 0:
            breakdown.append({
                'source_sport': specialized,
                'source_val': spec_dist,
                'source_unit': 'mi',
                'total_miles': spec_dist
            })

    summary['equity_stats'] = {
        'breakdown': breakdown,
        'unmatched': [] # Placeholder if you want to track unmatched strings later
    }

    return summary


# ---------------------------------------------------------------------------
# Equity helpers
# ---------------------------------------------------------------------------

_EQ_PATTERN = r'^[A-Za-z\[]*[Ee][Qq](\s|\d|$)'


def _equity_rates(settings):
    """
    Return a dict of per-sport equity conversion rates from settings.
    The reference sport's stored rate is overridden to 1.0.
    """
    from src.config import BIKE_TYPES, RUN_TYPES, HIKE_TYPES, PADDLE_TYPES
    ref  = settings.get('reference_sport', 'Bike')
    conv = settings.get('conversions', {})
    return {
        'ref':    ref,
        'bike':   1.0 if ref == 'Bike'   else conv.get('bike_miles_per_ref_unit',   1),
        'run':    1.0 if ref == 'Run'    else conv.get('run_miles_per_ref_unit',    1),
        'hike':   1.0 if ref == 'Hike'   else conv.get('hike_miles_per_ref_unit',   3),
        'paddle': 1.0 if ref == 'Paddle' else conv.get('paddle_miles_per_ref_unit', 2),
        'swim':   conv.get('swim_meters_per_ref_unit', 100),
        'ski':    conv.get('ski_vert_per_ref_unit',    1000),
    }


def _months_in_season(start, end):
    """Return list of month numbers (1-12) covered by [start, end], wrapping at year-end."""
    if start <= end:
        return list(range(start, end + 1))
    return list(range(start, 13)) + list(range(1, end + 1))


def filter_monthly_to_season(monthly_df, start_month, end_month):
    """Filter an already-aggregated monthly DataFrame (the aggregate_bike_by_month
    shape — one row per month, with a 'month' column) down to just the months
    in [start_month, end_month], reordered to season order (wraps past
    December when start > end, e.g. Nov-May). Used to scope a sport's monthly
    chart to its configured season boundary."""
    months = _months_in_season(start_month, end_month)
    order = {m: i for i, m in enumerate(months)}
    return (
        monthly_df[monthly_df['month'].isin(months)]
        .copy()
        .assign(_order=lambda d: d['month'].map(order))
        .sort_values('_order')
        .drop(columns='_order')
        .reset_index(drop=True)
    )


def bike_monthly_goal_series(settings):
    """
    Per-month bike-miles target for the year, returned as a list of length 12
    (index 0 = January).

    Two modes (settings['goals']['bike_monthly_mode']):
      - 'fixed':   every month = goals.bike_monthly_miles
      - 'derived': each month = monthly_total_target_miles
                                - (swim equiv in bike miles, if month in swim season)
                                - (ski equiv per ski-season-month, if month in ski season)

    Equity conversion: swim/ski native units are divided by the configured
    rates to get equity miles, then scaled to bike miles via bike_miles_per_ref_unit
    (which is 1.0 when Bike is the reference sport).
    """
    goals   = settings.get('goals', {})
    seasons = settings.get('seasons', {})
    mode    = goals.get('bike_monthly_mode', 'derived')

    if mode == 'fixed':
        fixed = float(goals.get('bike_monthly_miles', 150))
        return [fixed] * 12

    total   = float(goals.get('monthly_total_target_miles', 200))
    rates   = _equity_rates(settings)
    eq_to_bike = 1.0 if rates['ref'] == 'Bike' else float(rates['bike'])

    swim_months = set(_months_in_season(
        int(seasons.get('swim_start_month', 5)),
        int(seasons.get('swim_end_month',   9)),
    ))
    ski_months_list = _months_in_season(
        int(seasons.get('ski_start_month', 11)),
        int(seasons.get('ski_end_month',    5)),
    )
    ski_months = set(ski_months_list)
    num_ski_months = max(len(ski_months_list), 1)

    swim_meters_monthly = float(goals.get('swim_monthly_meters', 0))
    swim_equiv_bike     = (swim_meters_monthly / float(rates['swim'])) * eq_to_bike

    ski_vert_seasonal   = float(goals.get('ski_season_vert_ft', 0))
    ski_per_month_equiv = (ski_vert_seasonal / num_ski_months / float(rates['ski'])) * eq_to_bike

    out = []
    for m in range(1, 13):
        target = total
        if m in swim_months:
            target -= swim_equiv_bike
        if m in ski_months:
            target -= ski_per_month_equiv
        out.append(max(target, 0.0))
    return out


def _eq_prefix(name):
    """Uppercase name-prefix of an equity declaration: 'GEq 10'->'G', 'Eq 8'->''."""
    m = re.match(r'^([A-Za-z\[]*)[Ee][Qq]', str(name))
    return m.group(1).upper() if m else ''


def reconcile_equity_declarations(df, settings=None):
    """Mark manual equity-declaration activities and decide which count as
    'custom' equity, per the configured de-duplication policy.

    A *declaration* is any activity whose name matches the equity convention
    (_EQ_PATTERN, e.g. 'GEq 10'); its declared equity miles are its
    distance_miles. Policy comes from settings['equity_declarations']:
      - 'orphan' (default): a declaration counts only when it doesn't restate a
        real activity the app already converts — i.e. its name-prefix is absent
        from prefix_map (gardening, shoveling, stationary bike, …), OR no real
        activity of the mapped sport(s) falls within match_window_days.
      - 'all':  every declaration counts.
      - 'none': none count.

    Adds two boolean columns and returns the (copied) df:
      is_eq_declaration — name matches the convention (never a 'real' activity)
      eq_counts         — contributes custom equity under the policy
    """
    df = df.copy()
    df['is_eq_declaration'] = df['name'].str.match(_EQ_PATTERN, na=False)

    cfg     = (settings or {}).get('equity_declarations', {})
    enabled = cfg.get('enabled', True)
    policy  = cfg.get('policy', 'orphan')
    window  = int(cfg.get('match_window_days', 0))
    pmap    = {k.upper(): set(v) for k, v in cfg.get('prefix_map', {}).items()}

    decl = df['is_eq_declaration']
    if not enabled or policy == 'none':
        df['eq_counts'] = False
        return df
    if policy == 'all':
        df['eq_counts'] = decl
        return df

    # policy == 'orphan' — map each real activity day to the set of types done.
    real = df.loc[~decl]
    real_by_date = {}
    for d, t in zip(real['start_date_local'].dt.date, real['final_type']):
        real_by_date.setdefault(d, set()).add(t)

    def _counts(row):
        types = pmap.get(_eq_prefix(row['name']))
        if not types:
            return True   # no mapped sport → always an orphan (e.g. gardening)
        d0 = row['start_date_local'].date()
        for off in range(-window, window + 1):
            if real_by_date.get(d0 + timedelta(days=off), set()) & types:
                return False   # a real activity of the mapped sport is nearby
        return True

    df['eq_counts'] = False
    df.loc[decl, 'eq_counts'] = df.loc[decl].apply(_counts, axis=1)
    return df


def aggregate_equity_by_year(df, settings):
    """
    Equity miles per year, broken down by sport.

    Auto-calculated from actual activities: bike, run, ski, swim, hike, paddle.
    Custom equity (e.g. GEq gardening): Eq-named activities whose final_type is
    not a known auto-calculated sport — the activity's distance_miles is taken
    as the equity declaration directly.
    Redundant Eq activities (SEq, HEq) are excluded — those sports are now
    auto-calculated from real activities.
    """
    from src.config import (BIKE_TYPES, RUN_TYPES, SKI_TYPES, SWIM_TYPES,
                            HIKE_TYPES, PADDLE_TYPES)
    rates = _equity_rates(settings)

    df = reconcile_equity_declarations(df, settings)

    rows = []
    for year in sorted(df['year'].unique()):
        y    = df[df['year'] == year]
        real = ~y['is_eq_declaration']

        bike   = y[y['final_type'].isin(BIKE_TYPES)   & real]['distance_miles'].sum()   / rates['bike']
        run    = y[y['final_type'].isin(RUN_TYPES)    & real]['distance_miles'].sum()   / rates['run']
        ski    = y[y['final_type'].isin(SKI_TYPES)    & real]['elevation_feet'].sum()   / rates['ski']
        swim   = y[y['final_type'].isin(SWIM_TYPES)   & real]['distance'].sum()         / rates['swim']
        hike   = y[y['final_type'].isin(HIKE_TYPES)   & real]['distance_miles'].sum()   / rates['hike']
        paddle = y[y['final_type'].isin(PADDLE_TYPES) & real]['distance_miles'].sum()   / rates['paddle']

        # Custom equity: manual declarations that count under the de-dup policy
        custom = y[y['eq_counts']]['distance_miles'].sum()

        total = bike + run + ski + swim + hike + paddle + custom
        rows.append({'year': year, 'bike': bike, 'run': run, 'ski': ski,
                     'swim': swim, 'hike': hike, 'paddle': paddle,
                     'custom': custom, 'total': total})
    return pd.DataFrame(rows)


def equity_per_activity(df, settings):
    """Each counted activity's own equity miles, as ``df`` (reconciled) plus
    an ``equity`` column, restricted to rows that contribute (> 0).

    Same per-sport math and de-dup policy as :func:`aggregate_equity_by_year`
    — real activities convert at their sport's rate, counted manual
    declarations take their distance as-is, everything else is 0 — so the
    rows sum to that function's totals. Used for Combined's per-activity
    records/averages (biggest single effort, avg equity per activity)."""
    from src.config import (BIKE_TYPES, RUN_TYPES, SKI_TYPES, SWIM_TYPES,
                            HIKE_TYPES, PADDLE_TYPES)
    if df is None or df.empty:
        return df.assign(equity=pd.Series(dtype=float)) if df is not None else pd.DataFrame()
    rates = _equity_rates(settings)
    df = reconcile_equity_declarations(df, settings)
    real = ~df['is_eq_declaration']
    t = df['final_type']
    eq = pd.Series(0.0, index=df.index)
    for types, col, rate in [
        (BIKE_TYPES,   'distance_miles', rates['bike']),
        (RUN_TYPES,    'distance_miles', rates['run']),
        (SKI_TYPES,    'elevation_feet', rates['ski']),
        (SWIM_TYPES,   'distance',       rates['swim']),
        (HIKE_TYPES,   'distance_miles', rates['hike']),
        (PADDLE_TYPES, 'distance_miles', rates['paddle']),
    ]:
        m = t.isin(types) & real
        eq[m] = df.loc[m, col] / rate
    eq[df['eq_counts']] = df.loc[df['eq_counts'], 'distance_miles']
    out = df.assign(equity=eq.fillna(0.0))
    return out[out['equity'] > 0]


def equity_by_sport_recent(df, settings, days=14):
    """
    Equity miles earned per sport tab over the trailing ``days`` days
    (inclusive of today), keyed by sport_tabs settings key ('bike', 'snow',
    'swim', 'run', 'hike'). Mirrors aggregate_equity_by_year's per-sport math
    on a single trailing window instead of by calendar year; used to order
    the sidebar's View section by recent training emphasis rather than the
    fixed _SPORT_TAB_SPECS order. Paddle/custom aren't sidebar tabs and are
    omitted.
    """
    from src.config import BIKE_TYPES, RUN_TYPES, SKI_TYPES, SWIM_TYPES, HIKE_TYPES
    rates = _equity_rates(settings)

    df = reconcile_equity_declarations(df, settings)
    cutoff = pd.Timestamp.now().normalize() - timedelta(days=days - 1)
    recent = df[df['start_date_local'] >= cutoff]
    real   = ~recent['is_eq_declaration']

    return {
        'bike': recent[recent['final_type'].isin(BIKE_TYPES) & real]['distance_miles'].sum() / rates['bike'],
        'snow': recent[recent['final_type'].isin(SKI_TYPES)  & real]['elevation_feet'].sum() / rates['ski'],
        'swim': recent[recent['final_type'].isin(SWIM_TYPES) & real]['distance'].sum()       / rates['swim'],
        'run':  recent[recent['final_type'].isin(RUN_TYPES)  & real]['distance_miles'].sum() / rates['run'],
        'hike': recent[recent['final_type'].isin(HIKE_TYPES) & real]['distance_miles'].sum() / rates['hike'],
    }


def aggregate_equity_by_month(df, year, settings):
    """
    Equity miles per month (12 rows, 0-filled) for the given year.
    Mirrors aggregate_equity_by_year logic at monthly granularity.
    """
    import calendar as cal
    from src.config import (BIKE_TYPES, RUN_TYPES, SKI_TYPES, SWIM_TYPES,
                            HIKE_TYPES, PADDLE_TYPES)
    rates = _equity_rates(settings)

    df = reconcile_equity_declarations(df, settings)
    y_df = df[df['year'] == year].copy()
    y_df['month']  = y_df['start_date_local'].dt.month

    rows = []
    for m in range(1, 13):
        mo   = y_df[y_df['month'] == m]
        real = ~mo['is_eq_declaration']

        bike   = mo[mo['final_type'].isin(BIKE_TYPES)   & real]['distance_miles'].sum()  / rates['bike']
        run    = mo[mo['final_type'].isin(RUN_TYPES)    & real]['distance_miles'].sum()  / rates['run']
        ski    = mo[mo['final_type'].isin(SKI_TYPES)    & real]['elevation_feet'].sum()  / rates['ski']
        swim   = mo[mo['final_type'].isin(SWIM_TYPES)   & real]['distance'].sum()        / rates['swim']
        hike   = mo[mo['final_type'].isin(HIKE_TYPES)   & real]['distance_miles'].sum()  / rates['hike']
        paddle = mo[mo['final_type'].isin(PADDLE_TYPES) & real]['distance_miles'].sum()  / rates['paddle']
        custom = mo[mo['eq_counts']]['distance_miles'].sum()

        total = bike + run + ski + swim + hike + paddle + custom
        rows.append({
            'month': m,
            'month_name': cal.month_abbr[m],
            'bike': bike, 'run': run, 'ski': ski, 'swim': swim,
            'hike': hike, 'paddle': paddle, 'custom': custom,
            'total': total,
        })
    return pd.DataFrame(rows)


def rank_months_by_distance(df, value_col, n=None):
    """All-time per-(year, month) totals of ``value_col``, ranked descending.

    Returns DataFrame[year, month, label, value, count] where ``label`` is e.g.
    "Jul 2021" and ``count`` is the number of activities in that month. Used for
    the 'largest month' all-time stat and the top-months table. ``value`` is in
    the column's native units (bike distance_miles, swim distance metres, ski
    elevation_feet); callers convert/format for display. Pass ``n`` to cap rows.
    """
    import calendar as cal
    cols = ['year', 'month', 'label', 'value', 'count']
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)
    d = df.copy()
    d['_y'] = d['start_date_local'].dt.year
    d['_m'] = d['start_date_local'].dt.month
    g = (
        d.groupby(['_y', '_m'])
        .agg(value=(value_col, 'sum'), count=('id', 'count'))
        .reset_index()
        .rename(columns={'_y': 'year', '_m': 'month'})
    )
    g['label'] = g.apply(lambda r: f"{cal.month_abbr[int(r['month'])]} {int(r['year'])}", axis=1)
    # Rank by value descending; break ties by most-recent month first.
    g = g.sort_values(
        ['value', 'year', 'month'], ascending=[False, False, False],
    ).reset_index(drop=True)
    return g if n is None else g.head(n)


def rank_equity_months(df, settings, n=None):
    """All-time per-(year, month) total equity miles, ranked descending.

    Same shape as :func:`rank_months_by_distance` (year, month, label, value,
    count); ``value`` is total equity miles for that month, ``count`` the number
    of activities that month. Reuses :func:`aggregate_equity_by_month`.
    """
    import calendar as cal
    cols = ['year', 'month', 'label', 'value', 'count']
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)
    counts = (
        df.assign(_y=df['start_date_local'].dt.year,
                  _m=df['start_date_local'].dt.month)
        .groupby(['_y', '_m']).size()
    )
    rows = []
    for year in sorted(df['year'].unique()):
        md = aggregate_equity_by_month(df, year, settings)
        for _, r in md.iterrows():
            if r['total'] <= 0:
                continue
            m = int(r['month'])
            rows.append({
                'year': int(year), 'month': m,
                'label': f"{cal.month_abbr[m]} {int(year)}",
                'value': float(r['total']),
                'count': int(counts.get((int(year), m), 0)),
            })
    out = pd.DataFrame(rows, columns=cols)
    if out.empty:
        return out
    # Rank by value descending; break ties by most-recent month first.
    out = out.sort_values(
        ['value', 'year', 'month'], ascending=[False, False, False],
    ).reset_index(drop=True)
    return out if n is None else out.head(n)


def _week_range_label(monday, sunday):
    """Format an ISO week (Mon-Sun date pair) as e.g. 'Aug 25 - Aug 31, 2025',
    or 'Dec 29, 2025 - Jan 4, 2026' when the week spans a year boundary."""
    if monday.year == sunday.year:
        return f"{monday.strftime('%b')} {monday.day} - {sunday.strftime('%b')} {sunday.day}, {sunday.year}"
    return (f"{monday.strftime('%b')} {monday.day}, {monday.year} - "
            f"{sunday.strftime('%b')} {sunday.day}, {sunday.year}")


def rank_weeks_by_distance(df, value_col, n=None):
    """All-time per-ISO-week totals of ``value_col``, ranked descending.

    Weeks run Monday-Sunday (ISO 8601), mirroring rank_months_by_distance at
    week granularity for the 'Top Weeks' table. Returns DataFrame[iso_year,
    iso_week, label, value, count] where ``label`` is e.g. "Aug 25 - Aug 31,
    2025" and ``count`` is the number of activities that week. ``value`` is
    in the column's native units; callers convert/format for display. Pass
    ``n`` to cap rows.
    """
    cols = ['iso_year', 'iso_week', 'label', 'value', 'count']
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)
    d = df.copy()
    iso = d['start_date_local'].dt.isocalendar()
    d['_iso_year'] = iso['year']
    d['_iso_week'] = iso['week']
    g = (
        d.groupby(['_iso_year', '_iso_week'])
        .agg(value=(value_col, 'sum'), count=('id', 'count'))
        .reset_index()
        .rename(columns={'_iso_year': 'iso_year', '_iso_week': 'iso_week'})
    )

    def _label(row):
        monday = date.fromisocalendar(int(row['iso_year']), int(row['iso_week']), 1)
        return _week_range_label(monday, monday + timedelta(days=6))

    g['label'] = g.apply(_label, axis=1)
    # Rank by value descending; break ties by most-recent week first.
    g = g.sort_values(
        ['value', 'iso_year', 'iso_week'], ascending=[False, False, False],
    ).reset_index(drop=True)
    return g if n is None else g.head(n)


def rank_equity_weeks(df, settings, n=None):
    """All-time per-ISO-week total equity miles, ranked descending.

    Same shape as :func:`rank_weeks_by_distance` (iso_year, iso_week, label,
    value, count); ``value`` is total equity miles for that week (Mon-Sun).
    Mirrors :func:`rank_equity_months` at week granularity.
    """
    from src.config import (BIKE_TYPES, RUN_TYPES, SKI_TYPES, SWIM_TYPES,
                            HIKE_TYPES, PADDLE_TYPES)
    cols = ['iso_year', 'iso_week', 'label', 'value', 'count']
    if df is None or df.empty:
        return pd.DataFrame(columns=cols)

    rates = _equity_rates(settings)
    df = reconcile_equity_declarations(df, settings)
    iso = df['start_date_local'].dt.isocalendar()
    df = df.assign(_iso_year=iso['year'], _iso_week=iso['week'])

    rows = []
    for (iso_year, iso_week), wk in df.groupby(['_iso_year', '_iso_week']):
        real = ~wk['is_eq_declaration']
        bike   = wk[wk['final_type'].isin(BIKE_TYPES)   & real]['distance_miles'].sum() / rates['bike']
        run    = wk[wk['final_type'].isin(RUN_TYPES)    & real]['distance_miles'].sum() / rates['run']
        ski    = wk[wk['final_type'].isin(SKI_TYPES)    & real]['elevation_feet'].sum() / rates['ski']
        swim   = wk[wk['final_type'].isin(SWIM_TYPES)   & real]['distance'].sum()       / rates['swim']
        hike   = wk[wk['final_type'].isin(HIKE_TYPES)   & real]['distance_miles'].sum() / rates['hike']
        paddle = wk[wk['final_type'].isin(PADDLE_TYPES) & real]['distance_miles'].sum() / rates['paddle']
        custom = wk[wk['eq_counts']]['distance_miles'].sum()
        total = bike + run + ski + swim + hike + paddle + custom
        if total <= 0:
            continue
        monday = date.fromisocalendar(int(iso_year), int(iso_week), 1)
        rows.append({
            'iso_year': int(iso_year), 'iso_week': int(iso_week),
            'label': _week_range_label(monday, monday + timedelta(days=6)),
            'value': float(total), 'count': int(len(wk)),
        })
    out = pd.DataFrame(rows, columns=cols)
    if out.empty:
        return out
    out = out.sort_values(
        ['value', 'iso_year', 'iso_week'], ascending=[False, False, False],
    ).reset_index(drop=True)
    return out if n is None else out.head(n)


def compute_period_stats(df):
    """
    Compute wrapped-style stats for any pre-filtered period.
    Unlike compute_wrapped_stats, this accepts an arbitrary df slice —
    no specific year required, no prior-year comparison.
    """
    import calendar as cal

    if df.empty:
        return {}

    df = df.copy()

    totals = {
        'activities': len(df),
        'miles':      df['distance_miles'].sum(),
        'hours':      df['moving_time'].sum() / 3600,
        'vert_ft':    df['elevation_feet'].sum(),
    }

    # Sport breakdown
    sport = (
        df.groupby('final_type')
        .agg(
            activities=('id', 'count'),
            miles=('distance_miles', 'sum'),
            hours=('moving_time', lambda x: x.sum() / 3600),
            vert_ft=('elevation_feet', 'sum'),
        )
        .reset_index()
        .sort_values('activities', ascending=False)
    )

    # Longest single activity by distance
    la_row = df.loc[df['distance_miles'].idxmax()]
    longest_activity = {
        'name':  la_row['name'],
        'date':  la_row['start_date_local'].date(),
        'miles': la_row['distance_miles'],
        'type':  la_row['final_type'],
    }

    # Biggest week by distance
    iso = df['start_date_local'].dt.isocalendar()
    df['_iso_year'] = iso['year'].values
    df['_iso_week'] = iso['week'].values
    weekly = df.groupby(['_iso_year', '_iso_week'])['distance_miles'].sum()
    if not weekly.empty:
        bw_idx = weekly.idxmax()
        biggest_week = {'miles': weekly.max(), 'label': f"Week {bw_idx[1]}, {bw_idx[0]}"}
    else:
        biggest_week = {'miles': 0, 'label': 'N/A'}

    # Best vert day
    df['_date'] = df['start_date_local'].dt.date
    daily_vert = df.groupby('_date')['elevation_feet'].sum()
    bv_date = daily_vert.idxmax()
    best_vert_day = {'date': bv_date, 'vert_ft': daily_vert.max()}

    # Longest consecutive active streak
    dates = sorted(df['_date'].unique())
    max_streak = cur_streak = (1 if dates else 0)
    for i in range(1, len(dates)):
        if (dates[i] - dates[i - 1]).days == 1:
            cur_streak += 1
            max_streak = max(max_streak, cur_streak)
        else:
            cur_streak = 1

    # Fun facts
    fun_facts = {
        'everests':    totals['vert_ft'] / 29032,
        'earth_pct':   totals['miles'] / 24901 * 100,
        'days_moving': totals['hours'] / 24,
    }

    # Yearly breakdown
    yearly = (
        df.groupby('year')
        .agg(
            miles=('distance_miles', 'sum'),
            hours=('moving_time', lambda x: x.sum() / 3600),
            count=('id', 'count'),
        )
        .reset_index()
        .sort_values('year')
    )

    # Monthly breakdown — labels include year suffix when multiple years present
    df['_month'] = df['start_date_local'].dt.month
    multi_year = len(df['year'].unique()) > 1
    monthly = (
        df.groupby(['year', '_month'])
        .agg(
            miles=('distance_miles', 'sum'),
            hours=('moving_time', lambda x: x.sum() / 3600),
            count=('id', 'count'),
            days_active=('_date', 'nunique'),
        )
        .reset_index()
        .sort_values(['year', '_month'])
    )
    monthly['month_label'] = monthly.apply(
        lambda r: f"{cal.month_abbr[int(r['_month'])]} '{str(int(r['year']))[-2:]}"
                  if multi_year else cal.month_abbr[int(r['_month'])],
        axis=1,
    )

    return {
        'totals':           totals,
        'sport_breakdown':  sport,
        'longest_activity': longest_activity,
        'biggest_week':     biggest_week,
        'best_vert_day':    best_vert_day,
        'longest_streak':   max_streak,
        'fun_facts':        fun_facts,
        'yearly':           yearly,
        'monthly':          monthly,
    }


def _max_active_streak(dates):
    """Longest run of consecutive calendar days present in ``dates``."""
    dates = sorted(set(dates))
    if not dates:
        return 0
    mx = cur = 1
    for i in range(1, len(dates)):
        if (dates[i] - dates[i - 1]).days == 1:
            cur += 1
            mx = max(mx, cur)
        else:
            cur = 1
    return mx


def compute_records(period_df, alltime_df=None):
    """Peak efforts for ``period_df``, each flagged ``is_pr`` when it matches or
    beats the all-time best in ``alltime_df`` (same activity filter).

    Returns a list of {label, value (display str), is_pr}. Distance-based, so
    most meaningful for the default 'All activities' Wrapped view.
    """
    if period_df is None or period_df.empty:
        return []

    def _peaks(d):
        d = d.copy()
        by_day = d.groupby(d['start_date_local'].dt.date)
        iso = d['start_date_local'].dt.isocalendar()
        wk = (d.assign(_y=iso['year'].values, _w=iso['week'].values)
                .groupby(['_y', '_w'])['distance_miles'].sum())
        mo = d.groupby([d['start_date_local'].dt.year,
                        d['start_date_local'].dt.month])['distance_miles'].sum()
        return {
            'longest':  d['distance_miles'].max(),
            'dist_day': by_day['distance_miles'].sum().max(),
            'vert_day': by_day['elevation_feet'].sum().max(),
            'week':     wk.max() if not wk.empty else 0,
            'month':    mo.max() if not mo.empty else 0,
            'streak':   _max_active_streak(d['start_date_local'].dt.date.tolist()),
        }

    p = _peaks(period_df)
    a = _peaks(alltime_df) if (alltime_df is not None and not alltime_df.empty) else p
    eps = 1e-6
    specs = [
        ('Longest activity',       f"{p['longest']:,.1f} mi",  p['longest']  >= a['longest']  - eps),
        ('Most distance in a day', f"{p['dist_day']:,.1f} mi", p['dist_day'] >= a['dist_day'] - eps),
        ('Biggest week',           f"{p['week']:,.0f} mi",     p['week']     >= a['week']     - eps),
        ('Biggest month',          f"{p['month']:,.0f} mi",    p['month']    >= a['month']    - eps),
        ('Most vert in a day',     f"{p['vert_day']:,.0f} ft", p['vert_day'] >= a['vert_day'] - eps),
        ('Longest active streak',  f"{p['streak']} days",      p['streak']   >= a['streak']   - eps),
    ]
    return [{'label': l, 'value': v, 'is_pr': pr} for (l, v, pr) in specs]


def get_longest_activities(df, sort_col='distance_miles', n=20):
    """Returns the top n activities sorted by sort_col descending, breaking
    ties by most-recent-first (descending chronological order)."""
    if df.empty:
        return pd.DataFrame()
    return df.sort_values(
        [sort_col, 'start_date_local'], ascending=[False, False],
    ).head(n).reset_index(drop=True)


def aggregate_recent_months_by_sport(df, sport, n_months):
    """
    Returns a DataFrame comparing this year vs last year for the last n_months
    calendar months (ending with the current month).

    Columns: calendar_year, month_num, month_abbr, month_label,
             this_year_val, last_year_val, is_current.

    sport: 'bike' | 'bike_equity' | 'swim' | 'ski'
    Units: bike/bike_equity → miles, swim → meters, ski → vertical feet.
    """
    import calendar as cal
    from datetime import date as _date

    today = _date.today()

    # Build month window oldest→newest
    months = []
    y, m = today.year, today.month
    for _ in range(n_months):
        months.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    months.reverse()

    bike_types = ['Ride', 'VirtualRide', 'EBikeRide']
    ski_types  = ['AlpineSki', 'BackcountrySki', 'NordicSki', 'Snowboard']
    swim_types = ['Swim']

    df = df.copy()
    df['_m'] = df['start_date_local'].dt.month
    df['_y'] = df['start_date_local'].dt.year

    if sport == 'bike_equity':
        df['_is_eq'] = df['name'].str.match(_EQ_PATTERN, na=False)
        sport_df  = df[df['final_type'].isin(bike_types) & ~df['_is_eq']]
        value_col = 'distance_miles'
    elif sport == 'bike':
        sport_df  = df[df['final_type'].isin(bike_types)]
        value_col = 'distance_miles'
    elif sport == 'swim':
        sport_df  = df[df['final_type'].isin(swim_types)]
        value_col = 'distance'
    elif sport == 'ski':
        sport_df  = df[df['final_type'].isin(ski_types)]
        value_col = 'elevation_feet'
    else:
        return pd.DataFrame()

    def _total(year, month):
        mask = (sport_df['_y'] == year) & (sport_df['_m'] == month)
        return float(sport_df.loc[mask, value_col].sum())

    rows = []
    years_seen = set()
    for (y, m) in months:
        years_seen.add(y)
        rows.append({
            'calendar_year': y,
            'month_num':     m,
            'month_abbr':    cal.month_abbr[m],
            'this_year_val': _total(y, m),
            'last_year_val': _total(y - 1, m),
            'is_current':    (y == today.year and m == today.month),
        })

    result = pd.DataFrame(rows)
    # Include year suffix in label only when the window spans two calendar years
    if len(years_seen) > 1:
        result['month_label'] = result.apply(
            lambda r: f"{r['month_abbr']} '{str(r['calendar_year'])[-2:]}", axis=1
        )
    else:
        result['month_label'] = result['month_abbr']

    return result


def get_eq_activities(df, settings=None):
    """
    Returns all equity-declaration activities, sorted by date descending.
    Columns: id, date, name, final_type, eq_prefix, miles, year, month, counts —
    where ``counts`` marks the declarations that contribute custom equity under
    the configured de-dup policy (see reconcile_equity_declarations).
    """
    rec = reconcile_equity_declarations(df, settings)
    eq_df = rec[rec['is_eq_declaration']].copy()
    if eq_df.empty:
        return eq_df

    eq_df['eq_prefix'] = eq_df['name'].apply(_eq_prefix)
    eq_df['date']  = eq_df['start_date_local'].dt.date
    eq_df['month'] = eq_df['start_date_local'].dt.month
    return (
        eq_df[['id', 'date', 'name', 'final_type', 'eq_prefix', 'distance_miles',
               'year', 'month', 'eq_counts']]
        .rename(columns={'distance_miles': 'miles', 'eq_counts': 'counts'})
        .sort_values('date', ascending=False)
        .reset_index(drop=True)
    )


# Fixed color-identity order — must match charts._SPORT_COLORS exactly, since
# a bucket's color there is looked up by this same key.
_SPORT_BUCKETS = [
    ('bike',   'Bike'),
    ('swim',   'Swim'),
    ('ski',    'Ski'),
    ('run',    'Run'),
    ('hike',   'Hike'),
    ('paddle', 'Paddle'),
    ('custom', 'Custom'),
]


def bucket_distance_breakdown(df):
    """Distance-mile totals grouped into the app's fixed sport-color buckets
    (bike/swim/ski/run/hike/paddle/custom) — for chart forms, like a donut,
    where color must carry sport identity rather than an axis position.
    Returns columns [bucket, label, miles], only nonzero rows, always in the
    fixed color-order (never re-sorted by value — that's the CVD-safety
    mechanism, see charts._SPORT_COLORS)."""
    from src.config import (BIKE_TYPES, RUN_TYPES, SKI_TYPES, SWIM_TYPES,
                            HIKE_TYPES, PADDLE_TYPES)
    if df.empty:
        return pd.DataFrame(columns=['bucket', 'label', 'miles'])

    type_map = {
        'bike': BIKE_TYPES, 'run': RUN_TYPES, 'ski': SKI_TYPES,
        'swim': SWIM_TYPES, 'hike': HIKE_TYPES, 'paddle': PADDLE_TYPES,
    }

    def _bucket(t):
        for key, types in type_map.items():
            if t in types:
                return key
        return 'custom'

    d = df.copy()
    d['_bucket'] = d['final_type'].apply(_bucket)
    totals = d.groupby('_bucket')['distance_miles'].sum()

    rows = [
        {'bucket': key, 'label': label, 'miles': totals.get(key, 0)}
        for key, label in _SPORT_BUCKETS
        if totals.get(key, 0) > 0
    ]
    return pd.DataFrame(rows, columns=['bucket', 'label', 'miles'])


def build_daily_totals(df, max_days=371):
    """Per-day activity totals for a calendar-heatmap view, clipped to the
    trailing ``max_days`` of the filtered range (a multi-year 'All time'
    selection would otherwise produce thousands of cells for one grid).
    Returns columns: date, weekday (0=Mon .. 6=Sun), week_idx, miles, count —
    every day in range is present, zero-filled where there's no activity."""
    cols = ['date', 'weekday', 'week_idx', 'miles', 'count']
    if df.empty:
        return pd.DataFrame(columns=cols)

    d = df.copy()
    d['_date'] = d['start_date_local'].dt.date
    end = d['_date'].max()
    start = max(d['_date'].min(), end - timedelta(days=max_days - 1))
    d = d[d['_date'] >= start]

    daily = d.groupby('_date').agg(
        miles=('distance_miles', 'sum'),
        count=('id', 'count'),
    )
    all_days = pd.date_range(start, end, freq='D').date
    daily = daily.reindex(all_days, fill_value=0).rename_axis('date').reset_index()

    daily['weekday']  = daily['date'].apply(lambda x: x.weekday())
    daily['week_idx'] = daily['date'].apply(lambda x: (x - start).days // 7)
    return daily[cols]


def build_weekly_activity(df, max_weeks=52):
    """Per-ISO-week active/inactive flags for a weekly-streak grid, clipped to
    the trailing ``max_weeks`` of the filtered range (mirrors build_daily_totals'
    clipping so a multi-year 'All time' selection doesn't produce hundreds of
    cells). Returns columns: week_start (Monday date), active (bool), count —
    every week in range is present, zero-filled where there's no activity."""
    cols = ['week_start', 'active', 'count']
    if df.empty:
        return pd.DataFrame(columns=cols)

    d = df.copy()
    d['_date'] = d['start_date_local'].dt.date
    d['_week_start'] = d['_date'].apply(lambda x: x - timedelta(days=x.weekday()))

    end_week = d['_week_start'].max()
    start_week = max(d['_week_start'].min(), end_week - timedelta(weeks=max_weeks - 1))
    d = d[d['_week_start'] >= start_week]

    weekly = d.groupby('_week_start').agg(count=('id', 'count'))
    all_weeks = pd.date_range(start_week, end_week, freq='7D').date
    weekly = weekly.reindex(all_weeks, fill_value=0).rename_axis('week_start').reset_index()
    weekly['active'] = weekly['count'] > 0
    return weekly[cols]


def compute_weekly_streak(weekly_df):
    """Longest run of consecutive active weeks in ``weekly_df`` (as returned by
    build_weekly_activity). Returns {length, start, end} — start/end are the
    Monday of the streak's first/last active week, or None if no active week
    exists in range."""
    result = {'length': 0, 'start': None, 'end': None}
    if weekly_df.empty:
        return result

    run_start = None
    run_len = 0
    for _, row in weekly_df.iterrows():
        if row['active']:
            if run_len == 0:
                run_start = row['week_start']
            run_len += 1
            if run_len > result['length']:
                result = {'length': run_len, 'start': run_start, 'end': row['week_start']}
        else:
            run_len = 0
    return result


_STORY_MONTH_LABELS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                       'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']


def monthly_breakdown_for_year(df, year):
    """Per-calendar-month days-active/hours/miles for one year, always 12
    zero-filled rows (Jan-Dec) — used by the Wrapped Story carousel's
    days-active and hours slides, which shouldn't have to special-case
    missing months. Unlike compute_period_stats' monthly breakdown, this is
    scoped to a single fixed calendar year rather than an arbitrary period."""
    cols = ['month', 'label', 'days_active', 'hours', 'miles']
    sub = df[df['year'] == year]
    if sub.empty:
        return pd.DataFrame({
            'month': range(1, 13), 'label': _STORY_MONTH_LABELS,
            'days_active': [0] * 12, 'hours': [0.0] * 12, 'miles': [0.0] * 12,
        })[cols]

    month = sub['start_date_local'].dt.month
    by_days  = sub.assign(_d=sub['start_date_local'].dt.date).groupby(month)['_d'].nunique()
    by_hours = sub.groupby(month)['moving_time'].sum() / 3600
    by_miles = sub.groupby(month)['distance_miles'].sum()
    return pd.DataFrame({
        'month':       range(1, 13),
        'label':       _STORY_MONTH_LABELS,
        'days_active': [int(by_days.get(m, 0)) for m in range(1, 13)],
        'hours':       [round(float(by_hours.get(m, 0.0)), 1) for m in range(1, 13)],
        'miles':       [round(float(by_miles.get(m, 0.0)), 1) for m in range(1, 13)],
    })[cols]


def wrapped_story_data(df, year, top_n=4):
    """Assembles everything the Wrapped Story carousel needs for one calendar
    year into a single JSON-safe dict: totals, the monthly days/hours series,
    the longest weekly-activity streak (with its date range), and a
    top-sports leaderboard. Always scoped to 'All activities' for the year
    (manual equity declarations excluded), independent of whatever
    period/sport filter is selected elsewhere on the Wrapped Stories tab —
    a year-in-review, same as Strava's own. Returns None if there's no data
    for that year."""
    eq_mask = df['name'].str.match(_EQ_PATTERN, na=False)
    sub = df[(df['year'] == year) & ~eq_mask]
    if sub.empty:
        return None

    weekly = build_weekly_activity(sub, max_weeks=53)
    streak = compute_weekly_streak(weekly)
    bucket_df = bucket_distance_breakdown(sub)
    top_sports = bucket_df.sort_values('miles', ascending=False).head(top_n)

    return {
        'year':                 int(year),
        'total_miles':          round(float(sub['distance_miles'].sum()), 1),
        'total_hours':          round(float(sub['moving_time'].sum() / 3600)),
        'total_activities':     int(len(sub)),
        'active_days':          int(sub['start_date_local'].dt.date.nunique()),
        'total_vert_ft':        round(float(sub['elevation_feet'].sum())),
        'longest_streak_weeks': int(streak['length']),
        'streak_start':         str(streak['start']) if streak['start'] else None,
        'streak_end':           str(streak['end'] + timedelta(days=6)) if streak['end'] else None,
        'monthly':              monthly_breakdown_for_year(sub, year).to_dict('records'),
        'top_sports': [
            {'rank': i + 1, 'bucket': r['bucket'], 'label': r['label'], 'miles': r['miles']}
            for i, r in enumerate(top_sports.to_dict('records'))
        ],
    }