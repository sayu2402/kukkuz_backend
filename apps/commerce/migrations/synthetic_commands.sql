CREATE FUNCTION public.commerce_current_label(sku_id uuid, label_id bigint, at_time timestamptz)
RETURNS public.food_profiles_foodprofileversion
LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT v.*
    FROM public.catalog_productvariant sku
    JOIN public.catalog_product p ON p.id = sku.product_id
    JOIN public.food_profiles_foodprofileversion v ON v.id = p.food_profile_version_id
    JOIN public.food_profiles_variantlabel label ON label.version_id = v.id
        AND label.variant_id = sku.id
    WHERE sku.id = sku_id AND sku.archived_at IS NULL AND label.id = label_id
        AND p.status = 'published' AND v.profile_id = p.id AND v.synthetic
        AND v.state = 'approved' AND v.valid_until > at_time
        AND v.checklist = 'IN-retail-2026-12-v1'
        AND v.reviewed_scope_revision = p.food_scope_revision
        AND EXISTS (
            SELECT 1 FROM public.catalog_productcategory pc
            JOIN public.catalog_category c ON c.id = pc.category_id
            WHERE pc.product_id = p.id AND c.archived_at IS NULL
        )
        AND EXISTS (
            SELECT 1 FROM public.catalog_productmedia pm WHERE pm.product_id = p.id
                AND pm.variant_id IS NULL AND pm.is_primary AND pm.archived_at IS NULL
        )
        AND NOT EXISTS (
            SELECT 1 FROM public.catalog_productvariant active_sku
            WHERE active_sku.product_id = p.id AND active_sku.archived_at IS NULL
                AND NOT EXISTS (
                    SELECT 1 FROM public.food_profiles_variantlabel covered
                    LEFT JOIN public.catalog_productmedia panel ON panel.id = covered.panel_id
                    WHERE covered.variant_id = active_sku.id AND covered.version_id = v.id
                        AND (covered.panel_id IS NULL OR
                            (panel.archived_at IS NULL AND panel.variant_id = active_sku.id))
                )
        );
$$;
REVOKE ALL ON FUNCTION public.commerce_current_label(uuid,bigint,timestamptz) FROM PUBLIC;

CREATE FUNCTION public.commerce_synthetic_command(
    session_digest text, resource text, action text, target_id uuid,
    command_key text, args jsonb
) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    command_owner_id uuid;
    payload_fingerprint text := encode(sha256(convert_to(args::text,'UTF8')),'hex');
    mark public.commerce_market;
    listing public.commerce_listing;
    version public.food_profiles_foodprofileversion;
    policy public.commerce_marketpolicy;
    approval public.commerce_listingapproval;
    prior public.commerce_event;
    result jsonb;
    market_command boolean := resource = 'markets';
    operation text := resource || '.' || action;
    revision bigint := (args->>'expected_revision')::bigint;
    reason text := args->>'reason';
    evidence text := args->>'evidence_reference';
    deadline timestamptz := (args->>'valid_until')::timestamptz;
    label_id bigint := (args->>'label_id')::bigint;
    at_time timestamptz;
    current_state text;
    next_state text;
    current_revision bigint;
    sku_id uuid;
BEGIN
    SELECT identity_id INTO command_owner_id FROM public.staff_staffsession WHERE digest = session_digest;
    PERFORM 1 FROM public.staff_staffidentity
        WHERE id = command_owner_id AND enabled AND totp_nonce IS NOT NULL AND role = 'owner'
        FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (
        SELECT 1 FROM public.staff_staffsession
        WHERE digest = session_digest AND identity_id = command_owner_id AND expires_at > clock_timestamp()
    ) THEN
        RAISE EXCEPTION 'Commerce authority required' USING ERRCODE = '42501';
    END IF;
    IF resource IS NULL OR resource NOT IN ('markets','listings')
        OR action IS NULL OR action NOT IN ('create','approve','activate','suspend','revoke','archive')
        OR (action = 'create') IS DISTINCT FROM (target_id IS NULL)
        OR revision IS NULL OR revision < 0 OR reason IS NULL
        OR length(btrim(reason)) NOT BETWEEN 1 AND 250 OR length(reason) > 250
        OR command_key IS NULL OR command_key COLLATE "C" !~ '^[!-~]{1,100}$'
        OR payload_fingerprint IS NULL OR payload_fingerprint !~ '^[0-9a-f]{64}$'
    THEN
        RAISE EXCEPTION 'Invalid synthetic commerce command' USING ERRCODE = 'P0509';
    END IF;
    -- Staff identity, then the catalog/food writer lock, then commerce roots.
    PERFORM pg_advisory_xact_lock(597813992763481172::bigint);
    at_time := clock_timestamp();
    IF NOT EXISTS (
        SELECT 1 FROM public.staff_staffsession
        WHERE digest = session_digest AND identity_id = command_owner_id AND expires_at > at_time
    ) THEN
        RAISE EXCEPTION 'Commerce session expired' USING ERRCODE = '42501';
    END IF;
    SELECT e.* INTO prior FROM public.commerce_event e
        WHERE e.actor_id = command_owner_id
            AND e.action = operation AND e.target IS NOT DISTINCT FROM target_id
            AND e.key = command_key;
    IF FOUND THEN
        IF prior.fingerprint <> payload_fingerprint THEN
            RAISE EXCEPTION 'Idempotency conflict' USING ERRCODE = 'P0509';
        END IF;
        RETURN prior.result;
    END IF;

    IF action = 'create' THEN
        IF revision <> 0 THEN
            RAISE EXCEPTION 'Revision conflict' USING ERRCODE = 'P0509';
        END IF;
        IF market_command THEN
            IF coalesce(args->>'code','') !~ '^[-_a-zA-Z0-9]{1,24}$'
                OR coalesce(args->>'country','') !~ '^[A-Z]{2}$'
                OR coalesce(args->>'currency','') !~ '^[A-Z]{3}$' THEN
                RAISE EXCEPTION 'Invalid market' USING ERRCODE = 'P0509';
            END IF;
            INSERT INTO public.commerce_market(id,revision,state,code,country,currency)
                VALUES (gen_random_uuid(),1,'draft',args->>'code',args->>'country',args->>'currency')
                RETURNING * INTO mark;
        ELSE
            sku_id := (args->>'variant_id')::uuid;
            SELECT * INTO mark FROM public.commerce_market WHERE id = (args->>'market_id')::uuid;
            IF NOT FOUND OR NOT EXISTS (
                SELECT 1 FROM public.catalog_productvariant WHERE id = sku_id AND archived_at IS NULL
            ) THEN
                RAISE EXCEPTION 'Market or SKU unavailable' USING ERRCODE = 'P0002';
            END IF;
            IF mark.state = 'archived' THEN
                RAISE EXCEPTION 'Archived market' USING ERRCODE = 'P0509';
            END IF;
            INSERT INTO public.commerce_listing(id,revision,state,market_id,variant_id)
                VALUES (gen_random_uuid(),1,'draft',mark.id,sku_id) RETURNING * INTO listing;
        END IF;
    ELSE
        IF market_command THEN
            SELECT * INTO mark FROM public.commerce_market WHERE id = target_id FOR UPDATE;
            current_state := mark.state;
            current_revision := mark.revision;
        ELSE
            SELECT * INTO listing FROM public.commerce_listing WHERE id = target_id FOR UPDATE;
            current_state := listing.state;
            current_revision := listing.revision;
            SELECT * INTO mark FROM public.commerce_market WHERE id = listing.market_id;
            SELECT * INTO approval FROM public.commerce_listingapproval WHERE id = listing.approval_id;
        END IF;
        IF current_state IS NULL THEN
            RAISE EXCEPTION 'Commerce record unavailable' USING ERRCODE = 'P0002';
        END IF;
        IF current_state = 'archived' OR current_revision <> revision THEN
            RAISE EXCEPTION 'Revision conflict' USING ERRCODE = 'P0509';
        END IF;
        SELECT * INTO policy FROM public.commerce_marketpolicy WHERE id = mark.policy_id;
        next_state := current_state;
        CASE action
        WHEN 'approve' THEN
            IF deadline IS NULL OR deadline <= at_time OR evidence IS NULL
                OR length(btrim(evidence)) NOT BETWEEN 1 AND 200 OR length(evidence) > 200
            THEN
                RAISE EXCEPTION 'Approval evidence or expiry invalid' USING ERRCODE = 'P0509';
            END IF;
            IF market_command THEN
                IF (mark.country, mark.currency) <> ('IN','INR')
                    OR jsonb_typeof(args->'rules') IS DISTINCT FROM 'array'
                THEN
                    RAISE EXCEPTION 'Synthetic India policy required' USING ERRCODE = 'P0509';
                END IF;
                IF jsonb_array_length(args->'rules') NOT BETWEEN 1 AND 200 OR EXISTS (
                    SELECT 1 FROM jsonb_array_elements(args->'rules') rule
                    WHERE coalesce(rule->>'pin','') COLLATE "C" !~ '^[1-9][0-9]{5}$'
                        OR jsonb_typeof(rule->'allowed') IS DISTINCT FROM 'boolean'
                ) THEN
                    RAISE EXCEPTION 'Invalid destination rules' USING ERRCODE = 'P0509';
                END IF;
                INSERT INTO public.commerce_marketpolicy
                    (market_id,version,evidence_reference,valid_until,synthetic,approved_by_id)
                    VALUES (mark.id,revision+1,evidence,deadline,true,command_owner_id)
                    RETURNING id INTO mark.policy_id;
                INSERT INTO public.commerce_destinationrule(policy_id,pin,allowed)
                    SELECT mark.policy_id, rule->>'pin', (rule->>'allowed')::boolean
                    FROM jsonb_array_elements(args->'rules') rule;
            ELSE
                SELECT * INTO version FROM public.commerce_current_label(listing.variant_id,label_id,at_time);
                IF version.id IS NULL OR policy.id IS NULL OR NOT policy.synthetic
                    OR mark.state = 'archived' OR deadline > least(policy.valid_until,version.valid_until)
                THEN
                    RAISE EXCEPTION 'Current synthetic policy and label required' USING ERRCODE = 'P0509';
                END IF;
                INSERT INTO public.commerce_listingapproval
                    (listing_id,version,policy_id,label_id,food_version_id,evidence_reference,
                     valid_until,synthetic,approved_by_id)
                    VALUES (listing.id,revision+1,policy.id,label_id,version.id,evidence,deadline,true,command_owner_id)
                    RETURNING id INTO listing.approval_id;
            END IF;
            IF current_state = 'active' THEN next_state := 'suspended'; END IF;
        WHEN 'activate' THEN
            IF current_state NOT IN ('draft','suspended') OR policy.id IS NULL
                OR NOT policy.synthetic OR policy.valid_until <= at_time
                OR (mark.country,mark.currency) <> ('IN','INR')
            THEN
                RAISE EXCEPTION 'Current synthetic policy required' USING ERRCODE = 'P0509';
            END IF;
            IF market_command THEN
                IF NOT EXISTS (
                    SELECT 1 FROM public.commerce_destinationrule WHERE policy_id = policy.id AND allowed
                ) THEN
                    RAISE EXCEPTION 'No allowed destinations' USING ERRCODE = 'P0509';
                END IF;
            ELSE
                SELECT * INTO version FROM public.commerce_current_label(listing.variant_id,approval.label_id,at_time);
                IF mark.state <> 'active' OR approval.id IS NULL OR NOT approval.synthetic
                    OR approval.policy_id <> policy.id OR approval.valid_until <= at_time
                    OR version.id IS DISTINCT FROM approval.food_version_id
                THEN
                    RAISE EXCEPTION 'Current listing approval required' USING ERRCODE = 'P0509';
                END IF;
            END IF;
            next_state := 'active';
        WHEN 'suspend' THEN
            IF current_state <> 'active' THEN
                RAISE EXCEPTION 'Only active records can be suspended' USING ERRCODE = 'P0509';
            END IF;
            next_state := 'suspended';
        WHEN 'revoke' THEN
            IF market_command THEN mark.policy_id := NULL; ELSE listing.approval_id := NULL; END IF;
            next_state := 'suspended';
        WHEN 'archive' THEN next_state := 'archived';
        END CASE;
        IF market_command THEN
            UPDATE public.commerce_market m SET policy_id = mark.policy_id,
                revision = current_revision + 1, state = next_state
                WHERE m.id = mark.id RETURNING m.* INTO mark;
        ELSE
            UPDATE public.commerce_listing l SET approval_id = listing.approval_id,
                revision = current_revision + 1, state = next_state
                WHERE l.id = listing.id RETURNING l.* INTO listing;
        END IF;
    END IF;
    IF market_command THEN
        result := jsonb_build_object('id',mark.id,'revision',mark.revision,'state',mark.state,
            'code',mark.code,'country',mark.country,'currency',mark.currency,'approval_id',mark.policy_id);
    ELSE
        result := jsonb_build_object('id',listing.id,'revision',listing.revision,'state',listing.state,
            'market_id',listing.market_id,'variant_id',listing.variant_id,'approval_id',listing.approval_id);
    END IF;
    INSERT INTO public.commerce_event(id,actor_id,action,target,subject,reason,key,fingerprint,result,created_at)
        VALUES (gen_random_uuid(),command_owner_id,operation,target_id,(result->>'id')::uuid,
            reason,command_key,payload_fingerprint,result,clock_timestamp());
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION public.commerce_synthetic_command(text,text,text,uuid,text,jsonb) FROM PUBLIC;
