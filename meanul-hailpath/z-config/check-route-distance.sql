WITH live_routes AS (
    SELECT avg(ST_Length(route::geography)) AS route_m,
           avg(ST_Distance(pickup_point::geography, dropoff_point::geography)) AS chord_m,
           avg(ST_NPoints(route)) AS vertices
    FROM trips
    WHERE route IS NOT NULL AND ended_at > now() - interval '1 hour'
)
SELECT round((route_m / 1000)::numeric, 2) AS route_km,
       round((chord_m / 1000)::numeric, 2) AS chord_km,
       round(vertices) AS avg_vertices,
       coalesce(route_m > chord_m, false) AS valid_distance
FROM live_routes;
