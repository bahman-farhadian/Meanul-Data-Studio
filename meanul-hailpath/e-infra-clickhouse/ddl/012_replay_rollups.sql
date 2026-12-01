-- Refresh from canonical rows so retries cannot add to previous totals.
-- Spread the full scans across the refresh interval on a single host.

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.trip_stats_hourly_mv
REFRESH EVERY 1 MINUTE
TO hailpath.trip_stats_hourly
AS
SELECT
    toStartOfHour(event_time) AS hour,
    pickup_zone_id,
    count() AS completed_trips,
    toDecimal64(sum(ifNull(fare_final, toDecimal64(0, 2))), 2) AS revenue,
    toDecimal64(sum(ifNull(driver_payout, toDecimal64(0, 2))), 2) AS payout_total,
    sum(ifNull(surge_multiplier, 1)) AS surge_sum,
    sum(ifNull(route_km, 0)) AS route_km_total,
    countIf(actual_duration_s > predicted_duration_s) AS overrun_trips
FROM hailpath.trip_facts FINAL
WHERE final_status = 'completed'
GROUP BY hour, pickup_zone_id;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.trip_stats_daily_mv
REFRESH EVERY 1 MINUTE OFFSET 10 SECOND
TO hailpath.trip_stats_daily
AS
SELECT
    toDate(event_time) AS day,
    pickup_zone_id,
    count() AS completed_trips,
    toDecimal64(sum(ifNull(fare_final, toDecimal64(0, 2))), 2) AS revenue,
    toDecimal64(sum(ifNull(driver_payout, toDecimal64(0, 2))), 2) AS payout_total,
    sum(ifNull(surge_multiplier, 1)) AS surge_sum,
    sum(ifNull(route_km, 0)) AS route_km_total,
    countIf(actual_duration_s > predicted_duration_s) AS overrun_trips
FROM hailpath.trip_facts FINAL
WHERE final_status = 'completed'
GROUP BY day, pickup_zone_id;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.od_matrix_daily_mv
REFRESH EVERY 1 MINUTE OFFSET 20 SECOND
TO hailpath.od_matrix_daily
AS
SELECT
    toDate(event_time) AS day,
    pickup_zone_id,
    dropoff_zone_id,
    count() AS completed_trips,
    toDecimal64(sum(ifNull(fare_final, toDecimal64(0, 2))), 2) AS revenue,
    sum(ifNull(route_km, 0)) AS route_km_total
FROM hailpath.trip_facts FINAL
WHERE final_status = 'completed'
GROUP BY day, pickup_zone_id, dropoff_zone_id;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.trip_duration_percentiles_hourly_mv
REFRESH EVERY 1 MINUTE OFFSET 30 SECOND
TO hailpath.trip_duration_percentiles_hourly
AS
SELECT
    toStartOfHour(event_time) AS hour,
    pickup_zone_id,
    quantileState(0.5)(actual_duration_s) AS p50_state,
    quantileState(0.95)(actual_duration_s) AS p95_state
FROM hailpath.trip_facts FINAL
WHERE final_status = 'completed'
GROUP BY hour, pickup_zone_id;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.fulfilment_hourly_mv
REFRESH EVERY 1 MINUTE OFFSET 40 SECOND
TO hailpath.fulfilment_hourly
AS
SELECT
    toStartOfHour(ifNull(requested_at, event_time)) AS hour,
    pickup_zone_id,
    count() AS trips_ended,
    countIf(final_status = 'completed') AS completed,
    countIf(final_status = 'cancelled_by_passenger') AS cancelled_by_passenger,
    countIf(final_status = 'cancelled_by_driver') AS cancelled_by_driver,
    countIf(final_status = 'no_driver_found') AS no_driver_found,
    sum(cancelled_after_arrival) AS cancelled_after_arrival,
    sum(ifNull(toUInt64(greatest(match_s, 0)), 0)) AS match_s_sum,
    countIf(match_s IS NOT NULL) AS matched_trips,
    sum(ifNull(toUInt64(greatest(wait_s, 0)), 0)) AS wait_s_sum,
    countIf(wait_s IS NOT NULL) AS waited_trips
FROM hailpath.trip_facts FINAL
GROUP BY hour, pickup_zone_id;

CREATE MATERIALIZED VIEW IF NOT EXISTS hailpath.dispatch_funnel_hourly_mv
REFRESH EVERY 1 MINUTE OFFSET 50 SECOND
TO hailpath.dispatch_funnel_hourly
AS
SELECT
    toStartOfHour(offered_at) AS hour,
    pickup_zone_id,
    count() AS offers_made,
    countIf(status = 'accepted') AS offers_accepted,
    countIf(status = 'declined') AS offers_declined,
    countIf(status = 'expired') AS offers_expired,
    countIf(status = 'cancelled') AS offers_cancelled,
    sum(ifNull(eta_seconds, 0)) AS eta_seconds_sum,
    countIf(eta_seconds IS NOT NULL) AS eta_offers,
    sumIf(ifNull(eta_seconds, 0), status = 'accepted') AS accepted_eta_sum,
    sum(ifNull(response_s, 0)) AS response_s_sum,
    countIf(response_s IS NOT NULL) AS responses
FROM hailpath.dispatch_offers FINAL
GROUP BY hour, pickup_zone_id;
