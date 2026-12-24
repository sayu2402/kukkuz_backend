CREATE TRIGGER commerce_offer_version_sealed BEFORE UPDATE OR DELETE
ON public.commerce_offerversion FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();
CREATE TRIGGER commerce_offer_approval_sealed BEFORE UPDATE OR DELETE
ON public.commerce_offerapproval FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();
CREATE TRIGGER commerce_offer_scope_sealed BEFORE UPDATE OR DELETE
ON public.commerce_promotionscope FOR EACH ROW EXECUTE FUNCTION public.commerce_reject_history_change();

CREATE FUNCTION public.commerce_offer_command(
    session_digest text, offer_kind text, verb text, target_id uuid,
    command_key text, args jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    owner_id uuid;
    record public.commerce_offer;
    market public.commerce_market;
    listing public.commerce_listing;
    policy public.commerce_marketpolicy;
    listing_review public.commerce_listingapproval;
    approval public.commerce_offerapproval;
    version public.commerce_offerversion;
    previous public.commerce_offerschedule;
    prior public.commerce_event;
    now_at timestamptz;
    starts timestamptz;
    ends timestamptz;
    cutover timestamptz;
    revision bigint := (args->>'expected_revision')::bigint;
    operation text := offer_kind || '.' || verb;
    fingerprint_value text := encode(sha256(convert_to(args::text,'UTF8')),'hex');
    note text := args->>'reason';
    evidence text := args->>'evidence_reference';
    version_id uuid := (args->>'version_id')::uuid;
    selector jsonb;
    selector_id uuid;
    price bigint := (args->>'amount_minor')::bigint;
    whole boolean := coalesce((args->>'whole_market')::boolean,false);
    answer jsonb;
BEGIN
    SELECT identity_id INTO owner_id FROM public.staff_staffsession WHERE digest=session_digest;
    PERFORM 1 FROM public.staff_staffidentity
        WHERE id=owner_id AND enabled AND totp_nonce IS NOT NULL AND role='owner' FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Commerce authority required' USING ERRCODE='42501';
    END IF;
    PERFORM pg_advisory_xact_lock(597813992763481172::bigint);
    now_at := clock_timestamp();
    IF NOT EXISTS (SELECT 1 FROM public.staff_staffsession
        WHERE digest=session_digest AND identity_id=owner_id AND expires_at>now_at) THEN
        RAISE EXCEPTION 'Commerce session expired' USING ERRCODE='42501';
    END IF;
    IF offer_kind IS NULL OR offer_kind NOT IN ('price','promotion')
        OR verb IS NULL OR verb NOT IN ('create','version','submit','approve','publish','supersede','suspend','archive')
        OR (verb='create') IS DISTINCT FROM (target_id IS NULL)
        OR revision IS NULL OR revision<0 OR note IS NULL
        OR length(btrim(note)) NOT BETWEEN 1 AND 250 OR length(note)>250
        OR command_key IS NULL OR command_key COLLATE "C" !~ '^[!-~]{1,100}$' THEN
        RAISE EXCEPTION 'Invalid offer command' USING ERRCODE='P0509';
    END IF;
    SELECT e.* INTO prior FROM public.commerce_event e
        WHERE e.actor_id=owner_id AND e.action=operation
            AND e.target IS NOT DISTINCT FROM target_id AND e.key=command_key;
    IF FOUND THEN
        IF prior.fingerprint<>fingerprint_value THEN
            RAISE EXCEPTION 'Idempotency conflict' USING ERRCODE='P0509';
        END IF;
        RETURN prior.result;
    END IF;

    IF verb='create' THEN
        IF revision<>0 THEN RAISE EXCEPTION 'Revision conflict' USING ERRCODE='P0509'; END IF;
        IF offer_kind='price' THEN
            SELECT * INTO listing FROM public.commerce_listing WHERE id=(args->>'listing_id')::uuid;
            SELECT * INTO market FROM public.commerce_market WHERE id=listing.market_id;
        ELSE
            SELECT * INTO market FROM public.commerce_market WHERE id=(args->>'market_id')::uuid;
        END IF;
        IF market.id IS NULL OR (market.country,market.currency)<>('IN','INR')
            OR args->>'currency' IS DISTINCT FROM market.currency OR market.state='archived'
            OR listing.state='archived' THEN
            RAISE EXCEPTION 'Invalid offer market' USING ERRCODE='P0509';
        END IF;
        INSERT INTO public.commerce_offer(id,kind,market_id,listing_id,currency,revision,archived)
            VALUES(gen_random_uuid(),offer_kind,market.id,listing.id,market.currency,1,false)
            RETURNING * INTO record;
    ELSE
        SELECT * INTO record FROM public.commerce_offer WHERE id=target_id AND kind=offer_kind FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Offer unavailable' USING ERRCODE='P0002'; END IF;
        IF record.archived OR revision<>record.revision THEN
            RAISE EXCEPTION 'Revision conflict' USING ERRCODE='P0509';
        END IF;
        SELECT * INTO market FROM public.commerce_market WHERE id=record.market_id;
        SELECT * INTO listing FROM public.commerce_listing WHERE id=record.listing_id;
    END IF;

    IF verb IN ('create','version') THEN
        starts := (args->>'starts_at')::timestamptz;
        ends := (args->>'ends_at')::timestamptz;
        IF starts IS NULL OR ends IS NULL OR NOT isfinite(starts) OR NOT isfinite(ends)
            OR starts>=ends OR ends<=now_at
            OR (offer_kind='price' AND (price IS NULL OR price NOT BETWEEN 1 AND 1000000000
                OR args ?| ARRAY['basis_points','cap_minor','minimum_minor','priority','scopes','whole_market']))
            OR (offer_kind='promotion' AND (
                coalesce((args->>'priority')::integer,0) NOT BETWEEN -10000 AND 10000 OR
                jsonb_typeof(coalesce(args->'scopes','[]'::jsonb)) IS DISTINCT FROM 'array'
                OR jsonb_array_length(coalesce(args->'scopes','[]'::jsonb))>100
                OR whole IS DISTINCT FROM (jsonb_array_length(coalesce(args->'scopes','[]'::jsonb))=0)
            )) THEN
            RAISE EXCEPTION 'Invalid offer terms' USING ERRCODE='P0509';
        END IF;
        INSERT INTO public.commerce_offerversion
            (id,offer_id,number,starts_at,ends_at,amount_minor,basis_points,cap_minor,minimum_minor,
             priority,whole_market,author_id,created_at)
            VALUES(gen_random_uuid(),record.id,revision+1,starts,ends,price,
                   (args->>'basis_points')::smallint,(args->>'cap_minor')::bigint,
                   (args->>'minimum_minor')::bigint,coalesce((args->>'priority')::integer,0),
                   whole,owner_id,now_at)
            RETURNING * INTO version;
        FOR selector IN SELECT value FROM jsonb_array_elements(coalesce(args->'scopes','[]'::jsonb))
        LOOP
            selector_id := (selector->>'id')::uuid;
            INSERT INTO public.commerce_promotionscope(version_id,product_id,category_id,sku_id)
                VALUES(version.id,
                    CASE WHEN selector->>'kind'='product' THEN selector_id END,
                    CASE WHEN selector->>'kind'='category' THEN selector_id END,
                    CASE WHEN selector->>'kind'='sku' THEN selector_id END);
        END LOOP;
    ELSIF verb IN ('submit','approve','publish','supersede') THEN
        SELECT * INTO version FROM public.commerce_offerversion v WHERE v.id=version_id AND v.offer_id=record.id;
        IF NOT FOUND THEN RAISE EXCEPTION 'Offer version unavailable' USING ERRCODE='P0002'; END IF;
        SELECT * INTO policy FROM public.commerce_marketpolicy WHERE id=market.policy_id;
        SELECT * INTO listing_review FROM public.commerce_listingapproval WHERE id=listing.approval_id;
        IF market.state<>'active' OR policy.id IS NULL OR NOT policy.synthetic OR policy.valid_until<=now_at
            OR (offer_kind='price' AND (listing.state<>'active' OR listing_review.id IS NULL
                OR NOT listing_review.synthetic OR listing_review.valid_until<=now_at
                OR listing_review.policy_id<>policy.id OR NOT EXISTS (
                    SELECT 1 FROM public.commerce_current_label(listing.variant_id,listing_review.label_id,now_at) f
                    WHERE f.id=listing_review.food_version_id
                ))) THEN
            RAISE EXCEPTION 'Current synthetic approval required' USING ERRCODE='P0509';
        END IF;
        IF verb='submit' THEN
            IF EXISTS (SELECT 1 FROM public.commerce_event e WHERE e.subject=record.id
                       AND e.action=operation AND e.result->>'version_id'=version.id::text) THEN
                RAISE EXCEPTION 'Already submitted' USING ERRCODE='P0509';
            END IF;
        ELSIF verb='approve' THEN
            IF evidence IS NULL OR length(btrim(evidence)) NOT BETWEEN 1 AND 200 OR length(evidence)>200
                OR NOT EXISTS (SELECT 1 FROM public.commerce_event e WHERE e.subject=record.id
                    AND e.action=offer_kind||'.submit' AND e.result->>'version_id'=version.id::text) THEN
                RAISE EXCEPTION 'Submission and evidence required' USING ERRCODE='P0509';
            END IF;
            INSERT INTO public.commerce_offerapproval(version_id,listing_approval_id,market_policy_id,actor_id,
                                                     evidence_reference,created_at)
                VALUES(version.id,listing_review.id,policy.id,owner_id,evidence,now_at);
        ELSE
            SELECT * INTO approval FROM public.commerce_offerapproval a WHERE a.version_id=version.id;
            IF NOT FOUND OR approval.market_policy_id<>policy.id
                OR approval.listing_approval_id IS DISTINCT FROM listing_review.id THEN
                RAISE EXCEPTION 'Stale offer approval' USING ERRCODE='P0509';
            END IF;
            starts := greatest(version.starts_at,now_at);
            IF verb='supersede' THEN
                cutover := (args->>'cutover')::timestamptz;
                IF cutover IS NULL OR cutover<now_at OR cutover<version.starts_at THEN
                    RAISE EXCEPTION 'Invalid cutover' USING ERRCODE='P0509';
                END IF;
                SELECT * INTO previous FROM public.commerce_offerschedule s
                    WHERE s.offer_id=record.id AND NOT s.cancelled AND s.period @> cutover FOR UPDATE;
                IF NOT FOUND OR lower(previous.period)>=cutover THEN
                    RAISE EXCEPTION 'No elapsed segment at cutover' USING ERRCODE='P0509';
                END IF;
                UPDATE public.commerce_offerschedule s
                    SET period=tstzrange(lower(previous.period),cutover,'[)') WHERE s.id=previous.id;
                starts := cutover;
            END IF;
            IF version.ends_at<=starts THEN
                RAISE EXCEPTION 'Offer interval elapsed' USING ERRCODE='P0509';
            END IF;
            INSERT INTO public.commerce_offerschedule(offer_id,approval_id,period,cancelled)
                VALUES(record.id,approval.id,tstzrange(starts,version.ends_at,'[)'),false);
        END IF;
    ELSIF verb='suspend' THEN
        SELECT * INTO previous FROM public.commerce_offerschedule s WHERE s.offer_id=record.id
            AND s.id=(args->>'schedule_id')::bigint AND NOT s.cancelled AND upper(s.period)>now_at FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Schedule unavailable' USING ERRCODE='P0509'; END IF;
        UPDATE public.commerce_offerschedule s SET
            cancelled=lower(previous.period)>=now_at,
            period=CASE WHEN lower(previous.period)>=now_at THEN previous.period
                        ELSE tstzrange(lower(previous.period),now_at,'[)') END
            WHERE s.id=previous.id;
    ELSIF verb='archive' THEN
        IF EXISTS (SELECT 1 FROM public.commerce_offerschedule s
            WHERE s.offer_id=record.id AND NOT s.cancelled AND upper(s.period)>now_at) THEN
            RAISE EXCEPTION 'Current or scheduled publication exists' USING ERRCODE='P0509';
        END IF;
        record.archived := true;
    END IF;
    IF verb<>'create' THEN
        UPDATE public.commerce_offer o SET revision=o.revision+1, archived=record.archived
            WHERE o.id=record.id RETURNING o.* INTO record;
    END IF;
    answer := jsonb_build_object('id',record.id,'revision',record.revision,
        'market_id',record.market_id,'listing_id',record.listing_id,'currency',record.currency,
        'archived',record.archived,'kind',record.kind,'version_id',version.id,
        'previous_schedule_id',previous.id,'effective_start',starts);
    INSERT INTO public.commerce_event(id,actor_id,action,target,subject,reason,key,fingerprint,result,created_at)
        VALUES(gen_random_uuid(),owner_id,operation,target_id,record.id,note,command_key,fingerprint_value,answer,now_at);
    RETURN answer;
END;
$$;
REVOKE ALL ON FUNCTION public.commerce_offer_command(text,text,text,uuid,text,jsonb) FROM PUBLIC;
