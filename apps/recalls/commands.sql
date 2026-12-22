CREATE FUNCTION public.recall_command(actor uuid, target uuid, action text, expected bigint, token text,
 digest text, notes text, data jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
 current_incident public.recalls_incident%ROWTYPE;
 previous public.recalls_event%ROWTYPE;
 scope record;
 selected_rule uuid;
 event_id uuid := gen_random_uuid();
 reviewed uuid;
 reviewed_revision bigint;
 next_state text;
 linked_posting uuid;
 affected bigint;
 qualified boolean;
 source record;
 destination uuid;
 destination_balance bigint;
 moved bigint;
 marker bigint;
 carried_rule uuid;
BEGIN
 PERFORM set_config('lock_timeout','1500ms',true);
 PERFORM 1 FROM public.staff_staffidentity WHERE id=actor AND role='owner' AND enabled AND totp_nonce IS NOT NULL FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Recall authority required' USING ERRCODE='42501'; END IF;
 PERFORM public.inventory_reservation_lock();
 SELECT * INTO previous FROM public.recalls_event WHERE actor_id=actor AND key=token;
 IF FOUND THEN
   IF previous.fingerprint IS DISTINCT FROM digest OR previous.action IS DISTINCT FROM action
       OR (target IS NOT NULL AND previous.incident_id IS DISTINCT FROM target) THEN
      RAISE EXCEPTION 'Conflicting recall replay' USING ERRCODE='23514';
   END IF;
   RETURN previous.id;
 END IF;
 IF coalesce(length(btrim(notes)),0) NOT BETWEEN 1 AND 250 OR coalesce(length(token),0) NOT BETWEEN 1 AND 100 THEN
   RAISE EXCEPTION 'Recall reason and key required' USING ERRCODE='23514';
 END IF;
 IF action='create' THEN
   target := gen_random_uuid();
   INSERT INTO public.recalls_incident(id,reference,reporter_id,created_at,state,revision)
      VALUES(target, data->>'reference',actor,clock_timestamp(),'investigation',0);
 END IF;
 SELECT * INTO current_incident FROM public.recalls_incident WHERE id=target FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Unknown incident' USING ERRCODE='P0002'; END IF;
 IF current_incident.revision IS DISTINCT FROM expected THEN
   RAISE EXCEPTION 'Stale incident' USING ERRCODE='23514';
 END IF;
 SELECT EXISTS(SELECT 1 FROM public.inventory_reviewer q WHERE q.staff_id=actor AND q.synthetic
    AND q.valid_until>clock_timestamp() AND btrim(q.qualification_reference)<>'') INTO qualified;
 IF current_incident.state='closed' AND action NOT IN ('release','disposition','controlled_transfer') THEN
   RAISE EXCEPTION 'Incident closed' USING ERRCODE='23514';
 END IF;
 next_state := current_incident.state;
 IF action='activate' OR action='expand' THEN
   IF (action='activate') <> (current_incident.state='investigation')
      OR jsonb_typeof(data->'rules') IS DISTINCT FROM 'array' THEN
      RAISE EXCEPTION 'Invalid activation' USING ERRCODE='23514';
   END IF;
   IF jsonb_array_length(data->'rules') NOT BETWEEN 1 AND 50 OR
      (SELECT count(*) FROM public.recalls_rule WHERE incident_id=target)+jsonb_array_length(data->'rules')>250 THEN
      RAISE EXCEPTION 'Scope limit' USING ERRCODE='23514';
   END IF;
   next_state := 'active';
 ELSIF action IN ('narrow','release') THEN
   IF NOT qualified THEN RAISE EXCEPTION 'Qualified reviewer required' USING ERRCODE='42501'; END IF;
   selected_rule := (data->>'rule_id')::uuid;
   IF NOT EXISTS (
     SELECT 1 FROM public.recalls_restriction x JOIN public.recalls_rule r ON r.id=x.rule_id
     WHERE r.incident_id=target AND r.id=selected_rule AND (x.retired_id IS NULL)=(action='narrow')
   ) THEN RAISE EXCEPTION 'Wrong restriction state' USING ERRCODE='23514'; END IF;
   IF action='release' THEN
     affected := (data->>'balance_id')::bigint;
     IF NOT EXISTS (
       SELECT 1 FROM public.recalls_impact i JOIN public.inventory_balance b ON b.id=i.balance_id
       JOIN public.inventory_receipt rr ON rr.id=b.receipt_id JOIN public.inventory_batch lot ON lot.id=rr.batch_id
       JOIN public.inventory_location site ON site.id=b.location_id
       JOIN public.inventory_reviewer q ON q.staff_id=actor AND q.policy_reference=site.storage_policy_reference
       WHERE i.restriction_id=selected_rule AND i.balance_id=affected AND i.released_id IS NULL
          AND lot.synthetic AND q.synthetic AND q.valid_until>clock_timestamp()
     ) THEN RAISE EXCEPTION 'No qualified containment release' USING ERRCODE='23514'; END IF;
   ELSE next_state := 'active';
   END IF;
 ELSIF action='controlled_transfer' THEN
   selected_rule := (data->>'rule_id')::uuid;
   destination := (data->>'destination_id')::uuid;
   moved := (data->>'quantity')::bigint;
   SELECT b.id,b.location_id,b.receipt_id,rr.batch_id INTO source
      FROM public.recalls_impact i JOIN public.recalls_rule r ON r.id=i.restriction_id
      JOIN public.inventory_balance b ON b.id=i.balance_id
      JOIN public.inventory_receipt rr ON rr.id=b.receipt_id
      JOIN public.inventory_batch lot ON lot.id=rr.batch_id
      WHERE r.incident_id=target AND r.id=selected_rule AND b.id=(data->>'balance_id')::bigint
         AND lot.synthetic AND i.released_id IS NULL;
   IF NOT FOUND OR NOT qualified OR destination IS NULL OR destination=source.location_id
      OR moved IS NULL OR moved NOT BETWEEN 1 AND 1000000 OR NOT EXISTS (
         SELECT 1 FROM public.inventory_location l JOIN public.inventory_reviewer q
           ON q.policy_reference=l.storage_policy_reference
         WHERE l.id=destination AND l.active AND q.staff_id=actor AND q.synthetic
           AND q.valid_until>clock_timestamp()
      ) THEN RAISE EXCEPTION 'Controlled transfer authorization incomplete' USING ERRCODE='23514'; END IF;
   linked_posting := gen_random_uuid();
   INSERT INTO public.inventory_operation(id,created_at,actor_id,kind,batch_id,location_id,destination_id,receipt_id,
       quantity,from_hold,reason,evidence_reference,policy_reference,key,request_hash)
   VALUES(linked_posting,clock_timestamp(),actor,'transfer',source.batch_id,source.location_id,destination,
       source.receipt_id,moved,false,notes,coalesce(data->>'evidence',''),'recall',linked_posting::text,digest);
   IF next_state <> 'closed' THEN next_state := 'disposition'; END IF;
 ELSIF action='assess' AND next_state IN ('active','assessment') THEN next_state := 'assessment';
 ELSIF action='disposition' AND next_state <> 'investigation' THEN
   linked_posting := (data->>'posting_id')::uuid;
   IF linked_posting IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM public.inventory_operation op JOIN public.inventory_posted posted ON posted.operation_id=op.id
      JOIN public.inventory_movement m ON m.operation_id=op.id
      JOIN public.recalls_impact i ON i.balance_id=m.balance_id
      JOIN public.recalls_rule r ON r.id=i.restriction_id
      WHERE r.incident_id=target AND op.kind IN ('write_off','receive','hold')
   ) THEN RAISE EXCEPTION 'Posting does not match incident' USING ERRCODE='23514'; END IF;
   IF next_state <> 'closed' THEN next_state := 'disposition'; END IF;
 ELSIF action='review' AND next_state IN ('assessment','disposition','review') THEN
   IF NOT qualified OR current_incident.reporter_id=actor OR EXISTS (
      SELECT 1 FROM public.recalls_event e WHERE e.incident_id=target AND e.actor_id=actor
      AND e.action IN ('activate','expand','narrow','disposition')
   ) THEN RAISE EXCEPTION 'Independent qualified review required' USING ERRCODE='42501'; END IF;
   reviewed := actor;
   reviewed_revision := expected+1;
   next_state := 'review';
 ELSIF action='close' AND next_state='review' THEN
   IF current_incident.reviewer_id=actor THEN
      RAISE EXCEPTION 'Separate closure authority required' USING ERRCODE='42501';
   END IF;
   IF current_incident.review_revision IS DISTINCT FROM expected OR NOT EXISTS (
      SELECT 1 FROM public.inventory_reviewer
      WHERE staff_id=current_incident.reviewer_id AND synthetic AND valid_until>clock_timestamp()
        AND btrim(qualification_reference)<>''
   ) THEN RAISE EXCEPTION 'Stale or invalid review' USING ERRCODE='23514'; END IF;
   next_state := 'closed';
 ELSIF action IN ('create','investigate') THEN
   IF next_state='review' THEN next_state := 'assessment'; END IF;
 ELSE RAISE EXCEPTION 'Invalid recall transition' USING ERRCODE='23514';
 END IF;
 IF action IN ('review','disposition','release','narrow','controlled_transfer') AND coalesce(length(btrim(data->>'evidence')),0)=0 THEN
   RAISE EXCEPTION 'Private evidence reference required' USING ERRCODE='23514';
 END IF;
 INSERT INTO public.recalls_event(id,created_at,incident_id,actor_id,revision,action,reason,evidence,key,fingerprint,rule_id,posting_id)
 VALUES(event_id,clock_timestamp(),target,actor,expected+1,action,notes,coalesce(data->>'evidence',''),token,digest,selected_rule,linked_posting);
 IF action='controlled_transfer' THEN
   PERFORM public.inventory_apply_posting(linked_posting);
   SELECT id INTO STRICT destination_balance FROM public.inventory_balance
     WHERE receipt_id=source.receipt_id AND location_id=destination;
   FOR carried_rule IN
     SELECT i.restriction_id FROM public.recalls_impact i
     JOIN public.recalls_restriction x ON x.rule_id=i.restriction_id
     WHERE i.balance_id=source.id AND (x.retired_id IS NULL OR i.released_id IS NULL)
     ORDER BY i.restriction_id
   LOOP
     INSERT INTO public.inventory_eligibilitystop(balance_id,reason,created_at)
       VALUES(destination_balance,'recall_transfer',clock_timestamp()) RETURNING id INTO marker;
     INSERT INTO public.recalls_impact(restriction_id,balance_id,physical_at_match,stop_id)
       VALUES(carried_rule,destination_balance,moved,marker)
       ON CONFLICT(restriction_id,balance_id) DO UPDATE SET released_id=NULL;
   END LOOP;
 END IF;
 IF action IN ('activate','expand') THEN
   FOR scope IN SELECT * FROM jsonb_to_recordset(data->'rules')
     AS s(product_id uuid,variant_id uuid,batch_id uuid,version_id uuid,receipt_id uuid,location_id uuid)
   LOOP
     IF num_nonnulls(scope.product_id,scope.variant_id,scope.batch_id,scope.version_id,scope.receipt_id,scope.location_id)=0
       OR (scope.batch_id IS NULL AND scope.receipt_id IS NULL AND data->>'confirm_broad' IS DISTINCT FROM 'true')
       OR (SELECT count(DISTINCT inferred) FROM (
          SELECT scope.product_id inferred UNION ALL
          SELECT product_id FROM public.catalog_productvariant WHERE id=scope.variant_id UNION ALL
          SELECT v.product_id FROM public.inventory_batch b JOIN public.catalog_productvariant v ON v.id=b.variant_id WHERE b.id=scope.batch_id UNION ALL
          SELECT profile_id FROM public.food_profiles_foodprofileversion WHERE id=scope.version_id UNION ALL
          SELECT v.product_id FROM public.inventory_receipt r JOIN public.inventory_batch b ON b.id=r.batch_id JOIN public.catalog_productvariant v ON v.id=b.variant_id WHERE r.id=scope.receipt_id
       ) p)>1
       OR EXISTS (
          SELECT 1 FROM public.inventory_receipt r JOIN public.inventory_batch b ON b.id=r.batch_id
          LEFT JOIN public.food_profiles_variantlabel l ON l.id=b.label_id WHERE r.id=scope.receipt_id
          AND ((scope.batch_id IS NOT NULL AND scope.batch_id<>b.id) OR
               (scope.variant_id IS NOT NULL AND scope.variant_id<>b.variant_id) OR
               (scope.version_id IS NOT NULL AND scope.version_id IS DISTINCT FROM l.version_id))
       )
       OR EXISTS (
          SELECT 1 FROM public.inventory_batch b LEFT JOIN public.food_profiles_variantlabel l ON l.id=b.label_id
          WHERE b.id=scope.batch_id AND ((scope.variant_id IS NOT NULL AND scope.variant_id<>b.variant_id) OR
             (scope.version_id IS NOT NULL AND scope.version_id IS DISTINCT FROM l.version_id))
       ) THEN RAISE EXCEPTION 'Empty, contradictory or unconfirmed broad scope' USING ERRCODE='23514';
     END IF;
     selected_rule := gen_random_uuid();
     INSERT INTO public.recalls_rule(id,created_at,incident_id,revision,product_id,variant_id,batch_id,version_id,receipt_id,location_id)
     VALUES(selected_rule,clock_timestamp(),target,expected+1,scope.product_id,scope.variant_id,scope.batch_id,scope.version_id,scope.receipt_id,scope.location_id);
     INSERT INTO public.recalls_restriction(rule_id,started_id) VALUES(selected_rule,event_id);
     PERFORM public.recall_capture(selected_rule);
   END LOOP;
 END IF;
 IF action IN ('narrow','close') THEN
   UPDATE public.recalls_restriction x SET retired_id=event_id FROM public.recalls_rule r
      WHERE x.rule_id=r.id AND r.incident_id=target AND x.retired_id IS NULL
         AND (action='close' OR r.id=selected_rule);
 END IF;
 IF action='release' THEN
   UPDATE public.recalls_impact SET released_id=event_id
      WHERE restriction_id=selected_rule AND balance_id=affected;
 END IF;
 UPDATE public.recalls_incident SET state=next_state,revision=expected+1,
     reviewer_id=reviewed,review_revision=reviewed_revision WHERE id=target;
 INSERT INTO public.recalls_notice(event_id) VALUES(event_id);
 RETURN event_id;
END
$$;

CREATE FUNCTION public.recall_deliver_synthetic(max_count integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE changed integer;
BEGIN
 IF max_count IS NULL OR max_count NOT BETWEEN 1 AND 100 THEN
   RAISE EXCEPTION 'Invalid outbox batch' USING ERRCODE='23514';
 END IF;
 UPDATE public.recalls_notice SET delivered_at=clock_timestamp()
 WHERE event_id IN (SELECT event_id FROM public.recalls_notice WHERE delivered_at IS NULL
    ORDER BY event_id LIMIT max_count FOR UPDATE SKIP LOCKED);
 GET DIAGNOSTICS changed=ROW_COUNT;
 RETURN changed;
END
$$;
REVOKE ALL ON FUNCTION public.recall_command(uuid,uuid,text,bigint,text,text,text,jsonb),
 public.recall_deliver_synthetic(integer) FROM PUBLIC;
