-- Single database clock and snapshot for readiness, due work and recent grants.
WITH capacity AS (
  SELECT count(*) FILTER (WHERE ready_slots > 0) AS ready_nodes,
         coalesce(sum(ready_slots), 0) AS ready_slots,
         coalesce(sum(free_slots), 0) AS free_slots,
         count(diagnostic_id) AS active_diagnostics
  FROM judge_router_capacity
), legacy AS (
  SELECT count(*) AS online, count(*) FILTER (WHERE active_jobs < max_concurrency) AS idle
  FROM judge_nodes WHERE control_version=1 AND status='online' AND deleted_at IS NULL
    AND last_heartbeat_at > statement_timestamp() - interval '15 seconds'
), sample AS (
  SELECT mode, strategy, ready_slots, free_slots, active_diagnostics,
         CASE WHEN mode='dynamic' THEN ready_nodes ELSE online END AS nodes,
         CASE WHEN mode='dynamic' THEN free_slots ELSE idle END > 0 AS has_room,
         floor(extract(epoch FROM statement_timestamp()))::bigint AS sampled,
         :'previous'::jsonb AS prev
  FROM judge_router CROSS JOIN capacity CROSS JOIN legacy WHERE singleton
), events AS (
  SELECT priority,submission_id,self_test_id,not_before AS due,NULL::timestamptz AS grant_time
  FROM evaluations WHERE state='queued' AND cancel_requested_at IS NULL
    AND not_before<=statement_timestamp()
  UNION ALL
  -- Bound the history scan by ix_judge_attempts_created_at. No AMQP proxy for progress.
  SELECT e.priority,e.submission_id,e.self_test_id,NULL,coalesce(a.granted_at,a.created_at)
  FROM judge_attempts a JOIN evaluations e ON e.id=a.evaluation_id
  WHERE a.created_at >= statement_timestamp()-interval '15 minutes'
), lanes AS (
  SELECT e.priority,c.judge_node_group AS "group",coalesce(s.language,st.language) AS language,
         count(e.due) AS waiting,min(e.due) AS oldest,max(e.grant_time) AS last_grant
  FROM events e LEFT JOIN submissions s ON s.id=e.submission_id
  LEFT JOIN self_tests st ON st.id=e.self_test_id
  LEFT JOIN scheduled_contests c ON c.key=coalesce(s.contest_key,st.contest_key)
    AND c.starts_at<=statement_timestamp() AND c.ends_at>statement_timestamp()
  GROUP BY 1,2,3 HAVING count(e.due)>0
), backlog AS (
  -- dispatch_after is a retry clock: even a busy enqueue can move it forward.
  SELECT sum(total_count-enqueued_count-skipped_count) OVER () AS pending,
         id,created_at AS oldest,total_count-enqueued_count-skipped_count AS remaining
  FROM rejudge_jobs WHERE status IN ('queued','running')
    AND enqueued_count+skipped_count<total_count AND dispatch_after<=statement_timestamp()
  ORDER BY created_at,id LIMIT 1
), queues AS (
  SELECT priority,"group",language,waiting,oldest,last_grant,false AS rejudge_dispatch,
         NULL::uuid AS oldest_batch,NULL::int AS oldest_remaining FROM lanes
  UNION ALL
  SELECT 1,NULL,NULL,pending,oldest,NULL,true,id,remaining FROM backlog
), observations AS (
  SELECT q.*,floor(extract(epoch FROM statement_timestamp()-oldest))::bigint AS oldest_wait_seconds,
         has_room AND oldest<=statement_timestamp()-make_interval(secs=>:'max_wait'::int)
           AND (last_grant IS NULL OR last_grant<statement_timestamp()-interval '5 minutes')
           AS slow
  FROM queues q CROSS JOIN sample
), checks AS (
  SELECT o.*,coalesce(slow AND mode=prev->>'mode'
    AND sampled-(prev->>'sampled')::bigint BETWEEN 240 AND 450
    AND (last_grant IS NULL OR last_grant<to_timestamp((prev->>'sampled')::bigint))
    AND EXISTS (SELECT FROM jsonb_array_elements(prev->'queues') p
      WHERE p->'slow'='true'::jsonb AND p->'oldest'=to_jsonb(oldest)
        AND p->>'priority'=priority::text AND p->>'group' IS NOT DISTINCT FROM "group"
        AND p->>'language' IS NOT DISTINCT FROM language
        AND p->>'oldest_batch' IS NOT DISTINCT FROM oldest_batch::text
        AND p->>'oldest_remaining' IS NOT DISTINCT FROM oldest_remaining::text
        AND (p->>'rejudge_dispatch')::boolean=rejudge_dispatch),false) AS stalled
  FROM observations o CROSS JOIN sample
)
SELECT nodes,
  (SELECT count(*) FROM evaluations
   WHERE dead_lettered_at >= CASE
     WHEN :'since'::bigint > 0 THEN least(to_timestamp(:'since'::bigint) - interval '1 minute',
                                          statement_timestamp() - interval '5 minutes')
     ELSE statement_timestamp() - interval '6 minutes' END),
  sampled,
  json_build_object('mode',mode,'strategy',strategy,'v2_ready_slots',ready_slots,
    'v2_free_slots',free_slots,'active_diagnostics',active_diagnostics,'sampled',sampled,
    'rejudge_pending',coalesce((SELECT pending FROM backlog),0),
    'queues',coalesce((SELECT json_agg(checks ORDER BY oldest) FROM checks),'[]'),
    'stalled',EXISTS(SELECT FROM checks WHERE stalled))
FROM sample;
