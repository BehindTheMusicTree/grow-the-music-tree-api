CREATE OR REPLACE FUNCTION public.apply_genre_catalogue_deltas(changes jsonb)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
BEGIN
    IF changes = '[]'::jsonb THEN RETURN; END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_to_recordset(changes) AS d(genre_id uuid, n bigint)
        LEFT JOIN grow_genre_catalogue_count b ON b.genre_id IS NOT DISTINCT FROM d.genre_id
        WHERE d.n < 0 AND (b.id IS NULL OR b.tracks_count + d.n < 0)
    ) THEN RAISE EXCEPTION 'Genre catalogue count underflow; verify and repair the projection'; END IF;
    UPDATE grow_genre_catalogue_count b SET tracks_count = b.tracks_count + d.n
    FROM jsonb_to_recordset(changes) AS d(genre_id uuid, n bigint)
    WHERE b.genre_id IS NOT DISTINCT FROM d.genre_id;
    INSERT INTO grow_genre_catalogue_count (genre_id, tracks_count)
    SELECT d.genre_id, d.n FROM jsonb_to_recordset(changes) AS d(genre_id uuid, n bigint)
    WHERE d.n > 0 AND NOT EXISTS (
        SELECT 1 FROM grow_genre_catalogue_count b WHERE b.genre_id IS NOT DISTINCT FROM d.genre_id
    );
    DELETE FROM grow_genre_catalogue_count WHERE tracks_count = 0;
    UPDATE grow_genre_tree_version SET token = gen_random_uuid() WHERE id = 1;
END;
$function$;

CREATE OR REPLACE FUNCTION public.apply_genre_membership_deltas(changes jsonb)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
BEGIN
    IF changes = '[]'::jsonb THEN RETURN; END IF;
    IF EXISTS (
        SELECT 1 FROM jsonb_to_recordset(changes) AS d(playlist_id uuid, genre_id uuid, n bigint)
        LEFT JOIN grow_genre_membership_count b ON b.playlist_id = d.playlist_id AND b.genre_id IS NOT DISTINCT FROM d.genre_id
        WHERE d.n < 0 AND (b.id IS NULL OR b.tracks_count + d.n < 0)
    ) THEN
        RAISE EXCEPTION 'Genre membership count underflow; verify and repair the projection';
    END IF;
    UPDATE grow_genre_membership_count b SET tracks_count = b.tracks_count + d.n
    FROM jsonb_to_recordset(changes) AS d(playlist_id uuid, genre_id uuid, n bigint)
    WHERE b.playlist_id = d.playlist_id AND b.genre_id IS NOT DISTINCT FROM d.genre_id;
    INSERT INTO grow_genre_membership_count (playlist_id, genre_id, tracks_count)
    SELECT d.playlist_id, d.genre_id, d.n
    FROM jsonb_to_recordset(changes) AS d(playlist_id uuid, genre_id uuid, n bigint)
    WHERE d.n > 0 AND NOT EXISTS (
        SELECT 1 FROM grow_genre_membership_count b
        WHERE b.playlist_id = d.playlist_id AND b.genre_id IS NOT DISTINCT FROM d.genre_id
    );
    DELETE FROM grow_genre_membership_count WHERE tracks_count = 0;
END;
$function$;

CREATE OR REPLACE FUNCTION public.bump_genre_closure_version()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    UPDATE grow_genre_tree_version SET closure_token = gen_random_uuid() WHERE id = 1;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION public.bump_genre_tree_version()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    -- ponytail: single-row lock serializes every tracked write until its transaction commits, so a long
    -- import blocks other tree writers for its whole duration; move to per-tree rows or a sequence if that bites.
    UPDATE grow_genre_tree_version SET token = gen_random_uuid() WHERE id = 1;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION public.fill_rel_genre_from_track()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            SELECT genre_id INTO NEW.genre_id FROM grow_song WHERE track_id = NEW.track_id;
            RETURN NEW;
        END; $function$;

CREATE OR REPLACE FUNCTION public.genre_catalogue_s_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT genre_id, SUM(n)::bigint AS n FROM (SELECT genre_id, -n AS n FROM (SELECT s.genre_id, COUNT(*) AS n FROM the_music_tree_genre_kit_track t
        JOIN old_rows s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id) removals) changes
                        GROUP BY genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_catalogue_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_catalogue_s_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT genre_id, SUM(n)::bigint AS n FROM (SELECT genre_id, n FROM (SELECT s.genre_id, COUNT(*) AS n FROM the_music_tree_genre_kit_track t
        JOIN new_rows s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id) additions) changes
                        GROUP BY genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_catalogue_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_catalogue_s_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM old_rows o FULL JOIN new_rows n USING (track_id)
                    WHERE o.track_id IS NULL OR n.track_id IS NULL OR o.track_id IS DISTINCT FROM n.track_id OR o.genre_id IS DISTINCT FROM n.genre_id)
                    THEN RETURN NULL; END IF;
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT genre_id, SUM(n)::bigint AS n FROM (SELECT genre_id, n FROM (SELECT s.genre_id, COUNT(*) AS n FROM the_music_tree_genre_kit_track t
        JOIN new_rows s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id) additions UNION ALL SELECT genre_id, -n AS n FROM (SELECT s.genre_id, COUNT(*) AS n FROM the_music_tree_genre_kit_track t
        JOIN old_rows s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id) removals) changes
                        GROUP BY genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_catalogue_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_catalogue_t_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT genre_id, SUM(n)::bigint AS n FROM (SELECT genre_id, -n AS n FROM (SELECT s.genre_id, COUNT(*) AS n FROM old_rows t
        JOIN grow_song s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id) removals) changes
                        GROUP BY genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_catalogue_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_catalogue_t_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT genre_id, SUM(n)::bigint AS n FROM (SELECT genre_id, n FROM (SELECT s.genre_id, COUNT(*) AS n FROM new_rows t
        JOIN grow_song s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id) additions) changes
                        GROUP BY genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_catalogue_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_catalogue_t_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM old_rows o FULL JOIN new_rows n USING (uuid)
                    WHERE o.uuid IS NULL OR n.uuid IS NULL OR o.uuid IS DISTINCT FROM n.uuid OR o.user_id IS DISTINCT FROM n.user_id)
                    THEN RETURN NULL; END IF;
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT genre_id, SUM(n)::bigint AS n FROM (SELECT genre_id, n FROM (SELECT s.genre_id, COUNT(*) AS n FROM new_rows t
        JOIN grow_song s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id) additions UNION ALL SELECT genre_id, -n AS n FROM (SELECT s.genre_id, COUNT(*) AS n FROM old_rows t
        JOIN grow_song s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id) removals) changes
                        GROUP BY genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_catalogue_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_c_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN old_rows c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_c_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN new_rows c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_c_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    IF NOT EXISTS (SELECT 1 FROM old_rows o FULL JOIN new_rows n USING (playlist_id)
                        WHERE o.playlist_id IS NULL OR n.playlist_id IS NULL OR o.playlist_id IS DISTINCT FROM n.playlist_id OR o.type_id IS DISTINCT FROM n.type_id) THEN RETURN NULL; END IF;
                
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN new_rows c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions UNION ALL SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN old_rows c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_p_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN old_rows p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_p_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN new_rows p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_p_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    IF NOT EXISTS (SELECT 1 FROM old_rows o FULL JOIN new_rows n USING (uuid)
                        WHERE o.uuid IS NULL OR n.uuid IS NULL OR o.uuid IS DISTINCT FROM n.uuid OR o.user_id IS DISTINCT FROM n.user_id) THEN RETURN NULL; END IF;
                
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN new_rows p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions UNION ALL SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN old_rows p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_r_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM old_rows r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_r_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM new_rows r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_r_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    IF NOT EXISTS (SELECT 1 FROM old_rows o FULL JOIN new_rows n USING (id)
                        WHERE o.id IS NULL OR n.id IS NULL OR o.playlist_id IS DISTINCT FROM n.playlist_id OR o.track_id IS DISTINCT FROM n.track_id OR o.user_id IS DISTINCT FROM n.user_id) THEN RETURN NULL; END IF;
                
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM new_rows r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions UNION ALL SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM old_rows r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_s_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN old_rows s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_s_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN new_rows s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_s_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    IF NOT EXISTS (SELECT 1 FROM old_rows o FULL JOIN new_rows n USING (track_id)
                        WHERE o.track_id IS NULL OR n.track_id IS NULL OR o.track_id IS DISTINCT FROM n.track_id OR o.genre_id IS DISTINCT FROM n.genre_id) THEN RETURN NULL; END IF;
                
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN new_rows s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions UNION ALL SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN old_rows s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_t_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN old_rows t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_t_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN new_rows t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.genre_membership_t_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
                DECLARE changes jsonb;
                BEGIN
                    
                    IF NOT EXISTS (SELECT 1 FROM old_rows o FULL JOIN new_rows n USING (uuid)
                        WHERE o.uuid IS NULL OR n.uuid IS NULL OR o.uuid IS DISTINCT FROM n.uuid OR o.user_id IS DISTINCT FROM n.user_id) THEN RETURN NULL; END IF;
                
                    SELECT COALESCE(jsonb_agg(to_jsonb(d)), '[]'::jsonb) INTO changes FROM (
                        SELECT playlist_id, genre_id, SUM(n)::bigint AS n
                        FROM (SELECT playlist_id, genre_id, n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN new_rows t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) additions UNION ALL SELECT playlist_id, genre_id, -n AS n FROM (
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN old_rows t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ) removals) changes
                        GROUP BY playlist_id, genre_id HAVING SUM(n) <> 0
                    ) d;
                    PERFORM apply_genre_membership_deltas(changes);
                    RETURN NULL;
                END;
                $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_a_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, moved.node_id AS node_id, moved.weight AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id JOIN old_rows a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, -1), (NULL::bigint, 1)) moved(node_id, weight)
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_a_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, moved.node_id AS node_id, moved.weight AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id JOIN new_rows a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, 1), (NULL::bigint, -1)) moved(node_id, weight)
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_a_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING (id)
            WHERE o.id IS NULL OR n.id IS NULL OR o.track_id IS DISTINCT FROM n.track_id OR o.node_id IS DISTINCT FROM n.node_id OR o.dataset_id IS DISTINCT FROM n.dataset_id) THEN RETURN NULL; END IF;
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, moved.node_id AS node_id, moved.weight AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id JOIN old_rows a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, -1), (NULL::bigint, 1)) moved(node_id, weight)
        WHERE t.user_id IS NULL UNION ALL SELECT c.artist_id, moved.node_id AS node_id, moved.weight AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id JOIN new_rows a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, 1), (NULL::bigint, -1)) moved(node_id, weight)
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_add(a jsonb, b jsonb)
 RETURNS jsonb
 LANGUAGE sql
 IMMUTABLE
AS $function$
        SELECT coalesce(jsonb_object_agg(key, total) FILTER (WHERE total <> 0), '{}'::jsonb)
        FROM (
            SELECT key, sum(value::bigint) AS total
            FROM (SELECT * FROM jsonb_each_text(a) UNION ALL SELECT * FROM jsonb_each_text(b)) e
            GROUP BY key
        ) t $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_apply()
 RETURNS void
 LANGUAGE plpgsql
AS $function$
        BEGIN
            INSERT INTO grow_artist_selection_policy (policy)
                SELECT DISTINCT policy FROM pg_temp.artist_selection_delta WHERE policy IS NOT NULL AND policy <> '{}'::jsonb
                ON CONFLICT DO NOTHING;
            WITH grouped AS (
            SELECT artist_id, node_id, policy, sum(n)::bigint AS n FROM pg_temp.artist_selection_delta
            GROUP BY artist_id, node_id, policy HAVING sum(n) <> 0
        ), changes AS (
            SELECT artist_id, node_id, sum(n)::bigint AS catalogue,
                coalesce(sum(g.n) FILTER (WHERE g.policy = '{}'::jsonb), 0)::bigint AS attemptable,
                coalesce(jsonb_object_agg(p.id::text, g.n) FILTER (WHERE p.id IS NOT NULL), '{}'::jsonb) AS restricted
            FROM grouped g LEFT JOIN grow_artist_selection_policy p ON p.policy = g.policy AND g.policy <> '{}'::jsonb
            GROUP BY artist_id, node_id
        ) MERGE INTO grow_artist_selection_count b USING changes d
            ON b.artist_id = d.artist_id AND b.node_id IS NOT DISTINCT FROM d.node_id
            WHEN MATCHED AND b.catalogue + d.catalogue = 0 THEN DELETE
            WHEN MATCHED THEN UPDATE SET catalogue = b.catalogue + d.catalogue,
                attemptable = b.attemptable + d.attemptable,
                restricted = grow_artist_selection_add(b.restricted, d.restricted)
            WHEN NOT MATCHED AND d.catalogue <> 0 THEN
                INSERT (artist_id, node_id, catalogue, attemptable, restricted)
                VALUES (d.artist_id, d.node_id, d.catalogue, d.attemptable, d.restricted);
            DELETE FROM pg_temp.artist_selection_delta;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_begin()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        DECLARE active text := nullif(current_setting('grow.artist_selection_source', true), '');
        BEGIN
            PERFORM pg_advisory_xact_lock(716731928417);
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF active IS NOT NULL AND active <> TG_RELID::text THEN
                RAISE EXCEPTION 'Change only one artist selection source per SQL statement';
            END IF;
            PERFORM set_config('grow.artist_selection_source', TG_RELID::text, true);
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_c_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, -1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN old_rows c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_c_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, 1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN new_rows c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_c_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING (id)
            WHERE o.id IS NULL OR n.id IS NULL OR o.track_id IS DISTINCT FROM n.track_id OR o.artist_id IS DISTINCT FROM n.artist_id) THEN RETURN NULL; END IF;
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, -1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN old_rows c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL UNION ALL SELECT c.artist_id, a.node_id AS node_id, 1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN new_rows c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_gate()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'Song genre writes require READ COMMITTED isolation';
            END IF;
            PERFORM pg_advisory_xact_lock(716731928417);
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_reset()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN DELETE FROM grow_artist_selection_state; RETURN NULL; END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_s_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, -1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM old_rows s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_s_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, 1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM new_rows s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_s_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING (track_id)
            WHERE o.track_id IS NULL OR n.track_id IS NULL OR o.youtube_video_id IS DISTINCT FROM n.youtube_video_id OR o.youtube_unplayable_reason IS DISTINCT FROM n.youtube_unplayable_reason OR o.youtube_region_restriction IS DISTINCT FROM n.youtube_region_restriction) THEN RETURN NULL; END IF;
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, -1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM old_rows s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL UNION ALL SELECT c.artist_id, a.node_id AS node_id, 1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM new_rows s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_t_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, -1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN old_rows t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_t_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, 1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN new_rows t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_artist_selection_t_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.artist_selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.artist_selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM grow_artist_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING (uuid)
            WHERE o.uuid IS NULL OR n.uuid IS NULL OR o.user_id IS DISTINCT FROM n.user_id) THEN RETURN NULL; END IF;
            IF to_regclass('pg_temp.artist_selection_delta') IS NULL THEN
        CREATE TEMP TABLE artist_selection_delta (artist_id uuid, node_id bigint, policy jsonb, n bigint) ON COMMIT DELETE ROWS;
    END IF;
            INSERT INTO pg_temp.artist_selection_delta (artist_id, node_id, policy, n)
                SELECT artist_id, node_id, policy, n FROM (SELECT artist_id, node_id, policy, sum(weight)::bigint AS n FROM (SELECT c.artist_id, a.node_id AS node_id, -1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN old_rows t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL UNION ALL SELECT c.artist_id, a.node_id AS node_id, 1 AS weight, CASE
    WHEN s.youtube_video_id IS NULL OR s.youtube_unplayable_reason IS NOT NULL THEN NULL
    WHEN s.youtube_region_restriction IS NULL OR s.youtube_region_restriction->>'mode' = 'unrestricted'
        OR (s.youtube_region_restriction->>'mode' = 'blocked' AND s.youtube_region_restriction->'countries' = '[]'::jsonb)
        THEN '{}'::jsonb
    WHEN s.youtube_region_restriction->'countries' = '[]'::jsonb THEN NULL
    ELSE s.youtube_region_restriction
END AS policy
        FROM grow_song s JOIN new_rows t ON t.uuid = s.track_id JOIN the_music_tree_genre_kit_track_artists c ON c.track_id = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
        WHERE t.user_id IS NULL) r
        GROUP BY artist_id, node_id, policy HAVING sum(weight) <> 0) d;
            PERFORM grow_artist_selection_apply();
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_effective_genre(p_track uuid)
 RETURNS uuid
 LANGUAGE sql
 STABLE
AS $function$
        SELECT c.uuid FROM the_music_tree_genre_kit_genregraphattribution a
        JOIN the_music_tree_genre_kit_genregraphnode n ON n.id = a.node_id AND n.dataset_id = 'grow' AND n.is_active
        JOIN grow_criteria c ON c.graph_node_id = a.node_id
        WHERE a.track_id = p_track LIMIT 1 $function$;

CREATE OR REPLACE FUNCTION public.grow_graph_binding_guard()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.graph_node_id IS NOT NULL THEN
                    RAISE EXCEPTION 'Permanent graph binding cannot be deleted' USING ERRCODE = '23514';
                END IF;
                RETURN OLD;
            END IF;
            IF TG_OP = 'UPDATE' THEN
                IF OLD.graph_node_id IS NOT NULL AND (NEW.graph_node_id IS DISTINCT FROM OLD.graph_node_id OR NEW.semantic_identity IS DISTINCT FROM OLD.semantic_identity OR NEW.uuid IS DISTINCT FROM OLD.uuid) THEN
                    RAISE EXCEPTION 'Permanent graph binding cannot be changed' USING ERRCODE = '23514';
                END IF;
            END IF;
            IF NOT ((NEW.graph_node_id IS NULL AND NEW.semantic_identity IS NULL) OR
        EXISTS (SELECT 1 FROM the_music_tree_genre_kit_genregraphnode n WHERE n.id = NEW.graph_node_id
            AND n.dataset_id = 'grow' AND n.identity = NEW.semantic_identity)) THEN
                RAISE EXCEPTION 'Graph binding must match its dataset identity' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_graph_genre_guard()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF (TG_OP = 'DELETE' OR NEW.criteria_ptr_id IS DISTINCT FROM OLD.criteria_ptr_id)
                AND EXISTS (SELECT 1 FROM grow_criteria c WHERE c.uuid = OLD.criteria_ptr_id AND c.graph_node_id IS NOT NULL) THEN
                RAISE EXCEPTION 'Permanent graph genre cannot be deleted' USING ERRCODE = '23514';
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_reference_immutable()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
    BEGIN
        RAISE EXCEPTION '% on % refused: published reference history is immutable', TG_OP, TG_TABLE_NAME
            USING ERRCODE = 'integrity_constraint_violation';
    END $function$;

CREATE OR REPLACE FUNCTION public.grow_reference_revision_immutable()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
    BEGIN
        -- Lock first: a `status` filter would be pushed below the lock and skip a draft being published. The
        -- check is a second statement, whose snapshot shows that publication once the lock is granted.
        PERFORM 1 FROM grow_reference_changeset WHERE uuid IN (OLD.changeset_id, NEW.changeset_id) FOR SHARE;
        IF EXISTS (
            SELECT 1 FROM grow_reference_changeset
            WHERE uuid IN (OLD.changeset_id, NEW.changeset_id) AND status <> 'draft'
        ) THEN
            RAISE EXCEPTION '% on % refused: published reference history is immutable', TG_OP, TG_TABLE_NAME
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_a_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, moved.node_id AS node_id, moved.weight AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN old_rows a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, -1), (NULL, 1)) moved(node_id, weight) WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_a_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, moved.node_id AS node_id, moved.weight AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN new_rows a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, 1), (NULL, -1)) moved(node_id, weight) WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_a_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING (id)
            WHERE o.id IS NULL OR n.id IS NULL OR o.track_id IS DISTINCT FROM n.track_id OR o.node_id IS DISTINCT FROM n.node_id OR o.dataset_id IS DISTINCT FROM n.dataset_id) THEN RETURN NULL; END IF;
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, moved.node_id AS node_id, moved.weight AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN old_rows a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, -1), (NULL, 1)) moved(node_id, weight) WHERE t.user_id IS NULL UNION ALL SELECT s.track_id, moved.node_id AS node_id, moved.weight AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM grow_song s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id JOIN new_rows a ON a.track_id = s.track_id AND a.dataset_id = 'grow'
            CROSS JOIN LATERAL (VALUES (a.node_id, 1), (NULL, -1)) moved(node_id, weight) WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_apply(changes jsonb)
 RETURNS void
 LANGUAGE plpgsql
 STRICT
AS $function$
        BEGIN MERGE INTO grow_genre_selection_count b USING (
        SELECT * FROM jsonb_to_recordset(changes) AS delta(node_id bigint, country text, catalogue bigint, unknown_playable bigint, default_playable bigint, adjustment bigint)
        WHERE country IS NULL AND node_id IS NOT NULL
        ORDER BY node_id
    ) d ON b.node_id = d.node_id
    WHEN MATCHED AND b.catalogue + d.catalogue = 0 AND b.unknown_playable + d.unknown_playable = 0 AND b.default_playable + d.default_playable = 0 THEN DELETE
    WHEN MATCHED THEN UPDATE SET catalogue = b.catalogue + d.catalogue, unknown_playable = b.unknown_playable + d.unknown_playable, default_playable = b.default_playable + d.default_playable
    WHEN NOT MATCHED THEN INSERT (node_id, catalogue, unknown_playable, default_playable)
        VALUES (d.node_id, d.catalogue, d.unknown_playable, d.default_playable); MERGE INTO grow_genre_selection_count b USING (
        SELECT * FROM jsonb_to_recordset(changes) AS delta(node_id bigint, country text, catalogue bigint, unknown_playable bigint, default_playable bigint, adjustment bigint)
        WHERE country IS NULL AND node_id IS NULL
        ORDER BY node_id
    ) d ON b.node_id IS NULL
    WHEN MATCHED AND b.catalogue + d.catalogue = 0 AND b.unknown_playable + d.unknown_playable = 0 AND b.default_playable + d.default_playable = 0 THEN DELETE
    WHEN MATCHED THEN UPDATE SET catalogue = b.catalogue + d.catalogue, unknown_playable = b.unknown_playable + d.unknown_playable, default_playable = b.default_playable + d.default_playable
    WHEN NOT MATCHED THEN INSERT (node_id, catalogue, unknown_playable, default_playable)
        VALUES (d.node_id, d.catalogue, d.unknown_playable, d.default_playable); MERGE INTO grow_genre_selection_adjustment b USING (
        SELECT * FROM jsonb_to_recordset(changes) AS delta(node_id bigint, country text, catalogue bigint, unknown_playable bigint, default_playable bigint, adjustment bigint)
        WHERE country IS NOT NULL AND node_id IS NOT NULL
        ORDER BY node_id, country
    ) d ON b.node_id = d.node_id AND b.country = d.country
    WHEN MATCHED AND b.adjustment + d.adjustment = 0 THEN DELETE
    WHEN MATCHED THEN UPDATE SET adjustment = b.adjustment + d.adjustment
    WHEN NOT MATCHED THEN INSERT (node_id, country, adjustment)
        VALUES (d.node_id, d.country, d.adjustment); MERGE INTO grow_genre_selection_adjustment b USING (
        SELECT * FROM jsonb_to_recordset(changes) AS delta(node_id bigint, country text, catalogue bigint, unknown_playable bigint, default_playable bigint, adjustment bigint)
        WHERE country IS NOT NULL AND node_id IS NULL
        ORDER BY node_id, country
    ) d ON b.node_id IS NULL AND b.country = d.country
    WHEN MATCHED AND b.adjustment + d.adjustment = 0 THEN DELETE
    WHEN MATCHED THEN UPDATE SET adjustment = b.adjustment + d.adjustment
    WHEN NOT MATCHED THEN INSERT (node_id, country, adjustment)
        VALUES (d.node_id, d.country, d.adjustment); END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_begin()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        DECLARE active text := nullif(current_setting('grow.selection_source', true), '');
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF active IS NOT NULL AND active <> TG_RELID::text THEN
                RAISE EXCEPTION 'Change only one selection source per SQL statement';
            END IF;
            PERFORM set_config('grow.selection_source', TG_RELID::text, true);
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_reset()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            DELETE FROM grow_genre_selection_state; DELETE FROM grow_genre_selection_count; DELETE FROM grow_genre_selection_adjustment; RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_s_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, a.node_id AS node_id, -1 AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM old_rows s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow' WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_s_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, a.node_id AS node_id, 1 AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM new_rows s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow' WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_s_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING (track_id)
            WHERE o.track_id IS NULL OR n.track_id IS NULL OR o.youtube_video_id IS DISTINCT FROM n.youtube_video_id OR o.youtube_unplayable_reason IS DISTINCT FROM n.youtube_unplayable_reason OR o.youtube_region_restriction IS DISTINCT FROM n.youtube_region_restriction) THEN RETURN NULL; END IF;
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, a.node_id AS node_id, -1 AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM old_rows s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow' WHERE t.user_id IS NULL UNION ALL SELECT s.track_id, a.node_id AS node_id, 1 AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM new_rows s JOIN the_music_tree_genre_kit_track t ON t.uuid = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow' WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_t_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, a.node_id AS node_id, -1 AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM grow_song s JOIN old_rows t ON t.uuid = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow' WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_t_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, a.node_id AS node_id, 1 AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM grow_song s JOIN new_rows t ON t.uuid = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow' WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_selection_t_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT EXISTS (SELECT FROM grow_genre_selection_state WHERE id = 1 AND ready) THEN RETURN NULL; END IF;
            IF current_setting('grow.selection_source', true) = TG_RELID::text THEN
                PERFORM set_config('grow.selection_source', '', true);
            END IF;
            IF NOT EXISTS (SELECT FROM old_rows o FULL JOIN new_rows n USING (uuid)
            WHERE o.uuid IS NULL OR n.uuid IS NULL OR o.user_id IS DISTINCT FROM n.user_id) THEN RETURN NULL; END IF;
            PERFORM grow_selection_apply(jsonb_agg(to_jsonb(d))) FROM (WITH policies AS MATERIALIZED (
        SELECT node_id, policy, sum(weight)::bigint AS n FROM (SELECT s.track_id, a.node_id AS node_id, -1 AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM grow_song s JOIN old_rows t ON t.uuid = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow' WHERE t.user_id IS NULL UNION ALL SELECT s.track_id, a.node_id AS node_id, 1 AS weight,
        CASE WHEN s.youtube_video_id IS NOT NULL AND s.youtube_unplayable_reason IS NULL
             THEN coalesce(s.youtube_region_restriction, '{}'::jsonb) END AS policy
        FROM grow_song s JOIN new_rows t ON t.uuid = s.track_id LEFT JOIN the_music_tree_genre_kit_genregraphattribution a ON a.track_id = s.track_id AND a.dataset_id = 'grow' WHERE t.user_id IS NULL) r
        GROUP BY node_id, policy HAVING sum(weight) <> 0
    ), buckets AS (
        SELECT node_id, NULL::text AS country, sum(n)::bigint AS catalogue,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND NOT coalesce(
                policy->>'mode' = 'allowed' AND policy->'countries' = '[]'::jsonb, false)), 0)::bigint AS unknown_playable,
            coalesce(sum(n) FILTER (WHERE policy IS NOT NULL AND policy->>'mode' IS DISTINCT FROM 'allowed'), 0)::bigint
                AS default_playable, 0::bigint AS adjustment
        FROM policies GROUP BY node_id
        UNION ALL
        SELECT node_id, code, 0, 0, 0, sum(CASE policy->>'mode' WHEN 'allowed' THEN n ELSE -n END)::bigint
        FROM policies CROSS JOIN LATERAL (
            SELECT DISTINCT code FROM jsonb_array_elements_text(policy->'countries') codes(code)
        ) countries WHERE policy->>'mode' IN ('allowed', 'blocked') GROUP BY node_id, code
    ) SELECT node_id, country, catalogue, unknown_playable, default_playable, adjustment FROM buckets
        WHERE (catalogue, unknown_playable, default_playable, adjustment) <> (0, 0, 0, 0)) d;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_dataset()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('grow.membership_maintenance', true) = 'on' THEN RETURN NULL; END IF;
            IF EXISTS (SELECT 1 FROM changes WHERE key = 'grow') THEN
                UPDATE grow_song s SET genre_id = grow_effective_genre(s.track_id)
                WHERE s.genre_id IS DISTINCT FROM grow_effective_genre(s.track_id);
            END IF;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_fill()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF COALESCE(current_setting('grow.membership_maintenance', true), '') <> 'on' THEN NEW.genre_id := grow_effective_genre(NEW.track_id); END IF;
            RETURN NEW;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_gate()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'Song genre writes require READ COMMITTED isolation';
            END IF;
            PERFORM pg_advisory_xact_lock(716731928417);
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_genregraphattribution_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                IF current_setting('grow.membership_maintenance', true) = 'on' THEN RETURN NULL; END IF;
                IF NOT EXISTS (SELECT track_id FROM old_rows) THEN RETURN NULL; END IF;
                WITH scoped AS MATERIALIZED (
                    SELECT DISTINCT track_id FROM (SELECT track_id FROM old_rows) AS scope(track_id) WHERE track_id IS NOT NULL
                ), target AS MATERIALIZED (
                    SELECT track_id, grow_effective_genre(track_id) AS genre_id FROM scoped
                )
                UPDATE grow_song s SET genre_id = t.genre_id FROM target t
                WHERE s.track_id = t.track_id AND s.genre_id IS DISTINCT FROM t.genre_id;
                RETURN NULL;
            END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_genregraphattribution_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                IF current_setting('grow.membership_maintenance', true) = 'on' THEN RETURN NULL; END IF;
                IF NOT EXISTS (SELECT track_id FROM new_rows) THEN RETURN NULL; END IF;
                WITH scoped AS MATERIALIZED (
                    SELECT DISTINCT track_id FROM (SELECT track_id FROM new_rows) AS scope(track_id) WHERE track_id IS NOT NULL
                ), target AS MATERIALIZED (
                    SELECT track_id, grow_effective_genre(track_id) AS genre_id FROM scoped
                )
                UPDATE grow_song s SET genre_id = t.genre_id FROM target t
                WHERE s.track_id = t.track_id AND s.genre_id IS DISTINCT FROM t.genre_id;
                RETURN NULL;
            END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_genregraphattribution_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                IF current_setting('grow.membership_maintenance', true) = 'on' THEN RETURN NULL; END IF;
                IF NOT EXISTS (SELECT track_id FROM new_rows UNION SELECT track_id FROM old_rows) THEN RETURN NULL; END IF;
                WITH scoped AS MATERIALIZED (
                    SELECT DISTINCT track_id FROM (SELECT track_id FROM new_rows UNION SELECT track_id FROM old_rows) AS scope(track_id) WHERE track_id IS NOT NULL
                ), target AS MATERIALIZED (
                    SELECT track_id, grow_effective_genre(track_id) AS genre_id FROM scoped
                )
                UPDATE grow_song s SET genre_id = t.genre_id FROM target t
                WHERE s.track_id = t.track_id AND s.genre_id IS DISTINCT FROM t.genre_id;
                RETURN NULL;
            END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_genregraphnode_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                IF current_setting('grow.membership_maintenance', true) = 'on' THEN RETURN NULL; END IF;
                IF NOT EXISTS (SELECT track_id FROM the_music_tree_genre_kit_genregraphattribution WHERE node_id IN (SELECT n.id FROM new_rows n JOIN old_rows o ON o.id = n.id
            WHERE o.is_active IS DISTINCT FROM n.is_active OR o.dataset_id IS DISTINCT FROM n.dataset_id)) THEN RETURN NULL; END IF;
                WITH scoped AS MATERIALIZED (
                    SELECT DISTINCT track_id FROM (SELECT track_id FROM the_music_tree_genre_kit_genregraphattribution WHERE node_id IN (SELECT n.id FROM new_rows n JOIN old_rows o ON o.id = n.id
            WHERE o.is_active IS DISTINCT FROM n.is_active OR o.dataset_id IS DISTINCT FROM n.dataset_id)) AS scope(track_id) WHERE track_id IS NOT NULL
                ), target AS MATERIALIZED (
                    SELECT track_id, grow_effective_genre(track_id) AS genre_id FROM scoped
                )
                UPDATE grow_song s SET genre_id = t.genre_id FROM target t
                WHERE s.track_id = t.track_id AND s.genre_id IS DISTINCT FROM t.genre_id;
                RETURN NULL;
            END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_grow_criteria_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                IF current_setting('grow.membership_maintenance', true) = 'on' THEN RETURN NULL; END IF;
                IF NOT EXISTS (SELECT track_id FROM the_music_tree_genre_kit_genregraphattribution WHERE node_id IN (SELECT graph_node_id FROM old_rows WHERE graph_node_id IS NOT NULL)) THEN RETURN NULL; END IF;
                WITH scoped AS MATERIALIZED (
                    SELECT DISTINCT track_id FROM (SELECT track_id FROM the_music_tree_genre_kit_genregraphattribution WHERE node_id IN (SELECT graph_node_id FROM old_rows WHERE graph_node_id IS NOT NULL)) AS scope(track_id) WHERE track_id IS NOT NULL
                ), target AS MATERIALIZED (
                    SELECT track_id, grow_effective_genre(track_id) AS genre_id FROM scoped
                )
                UPDATE grow_song s SET genre_id = t.genre_id FROM target t
                WHERE s.track_id = t.track_id AND s.genre_id IS DISTINCT FROM t.genre_id;
                RETURN NULL;
            END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_grow_criteria_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                IF current_setting('grow.membership_maintenance', true) = 'on' THEN RETURN NULL; END IF;
                IF NOT EXISTS (SELECT track_id FROM the_music_tree_genre_kit_genregraphattribution WHERE node_id IN (SELECT graph_node_id FROM new_rows WHERE graph_node_id IS NOT NULL)) THEN RETURN NULL; END IF;
                WITH scoped AS MATERIALIZED (
                    SELECT DISTINCT track_id FROM (SELECT track_id FROM the_music_tree_genre_kit_genregraphattribution WHERE node_id IN (SELECT graph_node_id FROM new_rows WHERE graph_node_id IS NOT NULL)) AS scope(track_id) WHERE track_id IS NOT NULL
                ), target AS MATERIALIZED (
                    SELECT track_id, grow_effective_genre(track_id) AS genre_id FROM scoped
                )
                UPDATE grow_song s SET genre_id = t.genre_id FROM target t
                WHERE s.track_id = t.track_id AND s.genre_id IS DISTINCT FROM t.genre_id;
                RETURN NULL;
            END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_grow_criteria_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
            BEGIN
                IF current_setting('grow.membership_maintenance', true) = 'on' THEN RETURN NULL; END IF;
                IF NOT EXISTS (SELECT track_id FROM the_music_tree_genre_kit_genregraphattribution WHERE node_id IN (SELECT n.graph_node_id FROM new_rows n JOIN old_rows o ON o.uuid = n.uuid
            WHERE o.graph_node_id IS DISTINCT FROM n.graph_node_id AND n.graph_node_id IS NOT NULL
            UNION SELECT o.graph_node_id FROM new_rows n JOIN old_rows o ON o.uuid = n.uuid
            WHERE o.graph_node_id IS DISTINCT FROM n.graph_node_id AND o.graph_node_id IS NOT NULL)) THEN RETURN NULL; END IF;
                WITH scoped AS MATERIALIZED (
                    SELECT DISTINCT track_id FROM (SELECT track_id FROM the_music_tree_genre_kit_genregraphattribution WHERE node_id IN (SELECT n.graph_node_id FROM new_rows n JOIN old_rows o ON o.uuid = n.uuid
            WHERE o.graph_node_id IS DISTINCT FROM n.graph_node_id AND n.graph_node_id IS NOT NULL
            UNION SELECT o.graph_node_id FROM new_rows n JOIN old_rows o ON o.uuid = n.uuid
            WHERE o.graph_node_id IS DISTINCT FROM n.graph_node_id AND o.graph_node_id IS NOT NULL)) AS scope(track_id) WHERE track_id IS NOT NULL
                ), target AS MATERIALIZED (
                    SELECT track_id, grow_effective_genre(track_id) AS genre_id FROM scoped
                )
                UPDATE grow_song s SET genre_id = t.genre_id FROM target t
                WHERE s.track_id = t.track_id AND s.genre_id IS DISTINCT FROM t.genre_id;
                RETURN NULL;
            END; $function$;

CREATE OR REPLACE FUNCTION public.grow_song_genre_guard()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            IF NOT (COALESCE(current_setting('grow.song_genre_unchanged', true), '') <> 'on') THEN
                RAISE EXCEPTION 'grow_song.genre_id cannot change while grow.song_genre_unchanged is on'
                    USING ERRCODE = '23514';
            END IF;
            IF pg_trigger_depth() <= 1 AND COALESCE(current_setting('grow.membership_maintenance', true), '') <> 'on' AND NEW.genre_id IS NOT NULL
               AND NEW.genre_id IS DISTINCT FROM grow_effective_genre(NEW.track_id) THEN
                RAISE EXCEPTION 'grow_song.genre_id is derived from the grow dataset and cannot be written directly'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END; $function$;

CREATE OR REPLACE FUNCTION public.lock_genre_membership_sources()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Genre membership writes require READ COMMITTED isolation';
    END IF;
    -- Independent of rows so TRUNCATE/flush can empty the source tables and version
    -- singleton in any order. All writers take this before the legacy version-row lock.
    PERFORM pg_advisory_xact_lock(716731928417);
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION public.rebuild_genre_catalogue_counts()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            DELETE FROM grow_genre_catalogue_count;
            INSERT INTO grow_genre_catalogue_count (genre_id, tracks_count) SELECT s.genre_id, COUNT(*) AS n FROM the_music_tree_genre_kit_track t
        JOIN grow_song s ON s.track_id = t.uuid
        WHERE t.user_id IS NULL GROUP BY s.genre_id;
            UPDATE grow_genre_tree_version SET token = gen_random_uuid() WHERE id = 1;
            RETURN NULL;
        END;
        $function$;

CREATE OR REPLACE FUNCTION public.rebuild_genre_membership_counts()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            DELETE FROM grow_genre_membership_count;
            INSERT INTO grow_genre_membership_count (playlist_id, genre_id, tracks_count) 
        SELECT r.playlist_id, s.genre_id, COUNT(*) AS n
        FROM the_music_tree_genre_kit_track_playlist_rel r
        JOIN the_music_tree_genre_kit_track t ON t.uuid = r.track_id
        JOIN grow_song s ON s.track_id = t.uuid
        JOIN the_music_tree_genre_kit_playlist p ON p.uuid = r.playlist_id
        JOIN grow_criteria_playlist c ON c.playlist_id = p.uuid
        WHERE r.user_id IS NULL AND t.user_id IS NULL AND p.user_id IS NULL
          AND c.type_id = 0 AND (TRUE)
        GROUP BY r.playlist_id, s.genre_id
    ;
            RETURN NULL;
        END;
        $function$;

CREATE OR REPLACE FUNCTION public.sync_rel_genre_from_track()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            UPDATE the_music_tree_genre_kit_track_playlist_rel r SET genre_id = n.genre_id
            FROM new_rows n JOIN old_rows o ON o.track_id = n.track_id
            WHERE r.track_id = n.track_id AND o.genre_id IS DISTINCT FROM n.genre_id
              AND r.genre_id IS DISTINCT FROM n.genre_id;
            RETURN NULL;
        END; $function$;

CREATE OR REPLACE FUNCTION public.views_count_rel_delete()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    UPDATE grow_criteria_playlist cp SET views_count = cp.views_count - d.v
    FROM (
        SELECT o.playlist_id, sum(coalesce(s.youtube_view_count, 0)) AS v
        FROM old_rows o JOIN grow_song s ON s.track_id = o.track_id GROUP BY o.playlist_id
    ) d
    WHERE cp.playlist_id = d.playlist_id AND d.v <> 0;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION public.views_count_rel_insert()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    UPDATE grow_criteria_playlist cp SET views_count = cp.views_count + d.v
    FROM (
        SELECT n.playlist_id, sum(coalesce(s.youtube_view_count, 0)) AS v
        FROM new_rows n JOIN grow_song s ON s.track_id = n.track_id GROUP BY n.playlist_id
    ) d
    WHERE cp.playlist_id = d.playlist_id AND d.v <> 0;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION public.views_count_rel_truncate()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    UPDATE grow_criteria_playlist SET views_count = 0 WHERE views_count <> 0;
    RETURN NULL;
END;
$function$;

CREATE OR REPLACE FUNCTION public.views_count_song_update()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
    IF current_setting('grow.skip_views_count_song_update', true) = 'on' THEN
        RETURN NULL;
    END IF;
    UPDATE grow_criteria_playlist cp SET views_count = cp.views_count + d.v
    FROM (
        SELECT r.playlist_id,
            sum(coalesce(n.youtube_view_count, 0) - coalesce(o.youtube_view_count, 0)) AS v
        FROM new_rows n
        JOIN old_rows o ON o.track_id = n.track_id
        JOIN the_music_tree_genre_kit_track_playlist_rel r ON r.track_id = n.track_id
        WHERE n.youtube_view_count IS DISTINCT FROM o.youtube_view_count
        GROUP BY r.playlist_id
    ) d
    WHERE cp.playlist_id = d.playlist_id AND d.v <> 0;
    RETURN NULL;
END;
$function$;

CREATE TRIGGER bump_genre_closure_version AFTER INSERT OR DELETE OR UPDATE OF uuid, name, tree_name, graph_node_id OR TRUNCATE ON public.grow_criteria FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_closure_version();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_criteria FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER grow_graph_binding BEFORE INSERT OR DELETE OR UPDATE ON public.grow_criteria FOR EACH ROW EXECUTE FUNCTION grow_graph_binding_guard();
CREATE TRIGGER grow_song_genre_grow_criteria_delete AFTER DELETE ON public.grow_criteria REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_grow_criteria_delete();
CREATE TRIGGER grow_song_genre_grow_criteria_insert AFTER INSERT ON public.grow_criteria REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_grow_criteria_insert();
CREATE TRIGGER grow_song_genre_grow_criteria_update AFTER UPDATE ON public.grow_criteria REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_grow_criteria_update();
CREATE TRIGGER lock_genre_membership_sources BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_criteria FOR EACH STATEMENT EXECUTE FUNCTION lock_genre_membership_sources();
CREATE TRIGGER bump_genre_closure_version AFTER INSERT OR DELETE OR UPDATE OF criteria_id, playlist_id OR TRUNCATE ON public.grow_criteria_playlist FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_closure_version();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_criteria_playlist FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER genre_membership_c_delete AFTER DELETE ON public.grow_criteria_playlist REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_c_delete();
CREATE TRIGGER genre_membership_c_insert AFTER INSERT ON public.grow_criteria_playlist REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_c_insert();
CREATE TRIGGER genre_membership_c_update AFTER UPDATE ON public.grow_criteria_playlist REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_c_update();
CREATE TRIGGER lock_genre_membership_sources BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_criteria_playlist FOR EACH STATEMENT EXECUTE FUNCTION lock_genre_membership_sources();
CREATE TRIGGER rebuild_genre_membership_counts AFTER TRUNCATE ON public.grow_criteria_playlist FOR EACH STATEMENT EXECUTE FUNCTION rebuild_genre_membership_counts();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_genre FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER grow_graph_genre_delete BEFORE DELETE OR UPDATE OF criteria_ptr_id ON public.grow_genre FOR EACH ROW EXECUTE FUNCTION grow_graph_genre_guard();
CREATE TRIGGER lock_genre_membership_sources BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_genre FOR EACH STATEMENT EXECUTE FUNCTION lock_genre_membership_sources();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_genre_classification_parent FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_genre_classification_root FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER bump_genre_closure_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.grow_genre_closure FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_closure_version();
CREATE TRIGGER immutable BEFORE DELETE OR UPDATE ON public.grow_genre_edition FOR EACH ROW EXECUTE FUNCTION grow_reference_immutable();
CREATE TRIGGER immutable BEFORE DELETE OR UPDATE ON public.grow_reference_changeset FOR EACH ROW WHEN (((old.status)::text = 'published'::text)) EXECUTE FUNCTION grow_reference_immutable();
CREATE TRIGGER immutable BEFORE DELETE OR UPDATE ON public.grow_reference_content FOR EACH ROW EXECUTE FUNCTION grow_reference_immutable();
CREATE TRIGGER immutable BEFORE INSERT OR DELETE OR UPDATE ON public.grow_reference_revision FOR EACH ROW EXECUTE FUNCTION grow_reference_revision_immutable();
CREATE TRIGGER immutable BEFORE DELETE OR UPDATE ON public.grow_region_edition FOR EACH ROW EXECUTE FUNCTION grow_reference_immutable();
CREATE TRIGGER genre_catalogue_s_delete AFTER DELETE ON public.grow_song REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_catalogue_s_delete();
CREATE TRIGGER genre_catalogue_s_insert AFTER INSERT ON public.grow_song REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_catalogue_s_insert();
CREATE TRIGGER genre_catalogue_s_update AFTER UPDATE ON public.grow_song REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT WHEN ((COALESCE(current_setting('grow.song_genre_unchanged'::text, true), ''::text) <> 'on'::text)) EXECUTE FUNCTION genre_catalogue_s_update();
CREATE TRIGGER genre_membership_s_delete AFTER DELETE ON public.grow_song REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_s_delete();
CREATE TRIGGER genre_membership_s_insert AFTER INSERT ON public.grow_song REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_s_insert();
CREATE TRIGGER genre_membership_s_update AFTER UPDATE ON public.grow_song REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT WHEN ((COALESCE(current_setting('grow.song_genre_unchanged'::text, true), ''::text) <> 'on'::text)) EXECUTE FUNCTION genre_membership_s_update();
CREATE TRIGGER grow_artist_selection_begin BEFORE INSERT OR DELETE OR UPDATE OF track_id, youtube_video_id, youtube_unplayable_reason, youtube_region_restriction ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_begin();
CREATE TRIGGER grow_artist_selection_gate BEFORE INSERT OR DELETE OR TRUNCATE ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_gate();
CREATE TRIGGER grow_artist_selection_reset AFTER TRUNCATE ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_reset();
CREATE TRIGGER grow_artist_selection_s_delete AFTER DELETE ON public.grow_song REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_s_delete();
CREATE TRIGGER grow_artist_selection_s_insert AFTER INSERT ON public.grow_song REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_s_insert();
CREATE TRIGGER grow_artist_selection_s_update AFTER UPDATE ON public.grow_song REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_s_update();
CREATE TRIGGER grow_selection_gate BEFORE UPDATE OF youtube_video_id, youtube_unplayable_reason, youtube_region_restriction ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_gate();
CREATE TRIGGER grow_selection_reset AFTER TRUNCATE ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_reset();
CREATE TRIGGER grow_selection_s_delete AFTER DELETE ON public.grow_song REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_s_delete();
CREATE TRIGGER grow_selection_s_insert AFTER INSERT ON public.grow_song REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_s_insert();
CREATE TRIGGER grow_selection_s_update AFTER UPDATE ON public.grow_song REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_s_update();
CREATE TRIGGER grow_song_genre_fill BEFORE INSERT ON public.grow_song FOR EACH ROW EXECUTE FUNCTION grow_song_genre_fill();
CREATE TRIGGER grow_song_genre_guard BEFORE UPDATE OF genre_id ON public.grow_song FOR EACH ROW WHEN ((old.genre_id IS DISTINCT FROM new.genre_id)) EXECUTE FUNCTION grow_song_genre_guard();
CREATE TRIGGER lock_genre_membership_sources BEFORE INSERT OR DELETE OR UPDATE OF track_id, genre_id OR TRUNCATE ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION lock_genre_membership_sources();
CREATE TRIGGER rebuild_genre_catalogue_counts AFTER TRUNCATE ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION rebuild_genre_catalogue_counts();
CREATE TRIGGER rebuild_genre_membership_counts AFTER TRUNCATE ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION rebuild_genre_membership_counts();
CREATE TRIGGER selection_source_begin BEFORE INSERT OR DELETE OR UPDATE OF track_id, youtube_video_id, youtube_unplayable_reason, youtube_region_restriction ON public.grow_song FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_begin();
CREATE TRIGGER sync_rel_genre_from_track AFTER UPDATE ON public.grow_song REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT WHEN ((COALESCE(current_setting('grow.song_genre_unchanged'::text, true), ''::text) <> 'on'::text)) EXECUTE FUNCTION sync_rel_genre_from_track();
CREATE TRIGGER views_count_song_update AFTER UPDATE ON public.grow_song REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION views_count_song_update();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_criteriatype FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER lock_genre_membership_sources BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_criteriatype FOR EACH STATEMENT EXECUTE FUNCTION lock_genre_membership_sources();
CREATE TRIGGER bump_genre_closure_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_genregraphaccess FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_closure_version();
CREATE TRIGGER grow_artist_selection_a_delete AFTER DELETE ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_a_delete();
CREATE TRIGGER grow_artist_selection_a_insert AFTER INSERT ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_a_insert();
CREATE TRIGGER grow_artist_selection_a_update AFTER UPDATE ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_a_update();
CREATE TRIGGER grow_artist_selection_begin BEFORE INSERT OR DELETE OR UPDATE OF track_id, node_id, dataset_id ON public.the_music_tree_genre_kit_genregraphattribution FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_begin();
CREATE TRIGGER grow_artist_selection_reset AFTER TRUNCATE ON public.the_music_tree_genre_kit_genregraphattribution FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_reset();
CREATE TRIGGER grow_selection_a_delete AFTER DELETE ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_a_delete();
CREATE TRIGGER grow_selection_a_insert AFTER INSERT ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_a_insert();
CREATE TRIGGER grow_selection_a_update AFTER UPDATE ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_a_update();
CREATE TRIGGER grow_selection_reset AFTER TRUNCATE ON public.the_music_tree_genre_kit_genregraphattribution FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_reset();
CREATE TRIGGER grow_song_genre_gate BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_genregraphattribution FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_gate();
CREATE TRIGGER grow_song_genre_genregraphattribution_delete AFTER DELETE ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_genregraphattribution_delete();
CREATE TRIGGER grow_song_genre_genregraphattribution_insert AFTER INSERT ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_genregraphattribution_insert();
CREATE TRIGGER grow_song_genre_genregraphattribution_update AFTER UPDATE ON public.the_music_tree_genre_kit_genregraphattribution REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_genregraphattribution_update();
CREATE TRIGGER selection_source_begin BEFORE INSERT OR DELETE OR UPDATE OF track_id, node_id, dataset_id ON public.the_music_tree_genre_kit_genregraphattribution FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_begin();
CREATE TRIGGER grow_song_genre_gate BEFORE INSERT OR DELETE OR UPDATE ON public.the_music_tree_genre_kit_genregraphattributionevidence FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_gate();
CREATE TRIGGER bump_genre_closure_version AFTER INSERT OR DELETE OR UPDATE OF revision OR TRUNCATE ON public.the_music_tree_genre_kit_genregraphdataset FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_closure_version();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OF revision OR TRUNCATE ON public.the_music_tree_genre_kit_genregraphdataset FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER grow_song_genre_dataset_delete AFTER DELETE ON public.the_music_tree_genre_kit_genregraphdataset REFERENCING OLD TABLE AS changes FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_dataset();
CREATE TRIGGER grow_song_genre_gate BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_genregraphdataset FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_gate();
CREATE TRIGGER bump_genre_closure_version AFTER INSERT OR DELETE OR UPDATE OF is_active, dataset_id OR TRUNCATE ON public.the_music_tree_genre_kit_genregraphnode FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_closure_version();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_genregraphnode FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER grow_song_genre_gate BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_genregraphnode FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_gate();
CREATE TRIGGER grow_song_genre_genregraphnode_update AFTER UPDATE ON public.the_music_tree_genre_kit_genregraphnode REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_song_genre_genregraphnode_update();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OF uuid, created_on, updated_on, user_id OR TRUNCATE ON public.the_music_tree_genre_kit_playlist FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER genre_membership_p_delete AFTER DELETE ON public.the_music_tree_genre_kit_playlist REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_p_delete();
CREATE TRIGGER genre_membership_p_insert AFTER INSERT ON public.the_music_tree_genre_kit_playlist REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_p_insert();
CREATE TRIGGER genre_membership_p_update AFTER UPDATE ON public.the_music_tree_genre_kit_playlist REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_p_update();
CREATE TRIGGER lock_genre_membership_sources BEFORE INSERT OR DELETE OR UPDATE OF uuid, created_on, updated_on, user_id OR TRUNCATE ON public.the_music_tree_genre_kit_playlist FOR EACH STATEMENT EXECUTE FUNCTION lock_genre_membership_sources();
CREATE TRIGGER rebuild_genre_membership_counts AFTER TRUNCATE ON public.the_music_tree_genre_kit_playlist FOR EACH STATEMENT EXECUTE FUNCTION rebuild_genre_membership_counts();
CREATE TRIGGER genre_catalogue_t_delete AFTER DELETE ON public.the_music_tree_genre_kit_track REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_catalogue_t_delete();
CREATE TRIGGER genre_catalogue_t_insert AFTER INSERT ON public.the_music_tree_genre_kit_track REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_catalogue_t_insert();
CREATE TRIGGER genre_catalogue_t_update AFTER UPDATE ON public.the_music_tree_genre_kit_track REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_catalogue_t_update();
CREATE TRIGGER genre_membership_t_delete AFTER DELETE ON public.the_music_tree_genre_kit_track REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_t_delete();
CREATE TRIGGER genre_membership_t_insert AFTER INSERT ON public.the_music_tree_genre_kit_track REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_t_insert();
CREATE TRIGGER genre_membership_t_update AFTER UPDATE ON public.the_music_tree_genre_kit_track REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_t_update();
CREATE TRIGGER grow_artist_selection_begin BEFORE INSERT OR DELETE OR UPDATE OF uuid, user_id ON public.the_music_tree_genre_kit_track FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_begin();
CREATE TRIGGER grow_artist_selection_gate BEFORE INSERT OR DELETE OR UPDATE OF user_id OR TRUNCATE ON public.the_music_tree_genre_kit_track FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_gate();
CREATE TRIGGER grow_artist_selection_reset AFTER TRUNCATE ON public.the_music_tree_genre_kit_track FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_reset();
CREATE TRIGGER grow_artist_selection_t_delete AFTER DELETE ON public.the_music_tree_genre_kit_track REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_t_delete();
CREATE TRIGGER grow_artist_selection_t_insert AFTER INSERT ON public.the_music_tree_genre_kit_track REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_t_insert();
CREATE TRIGGER grow_artist_selection_t_update AFTER UPDATE ON public.the_music_tree_genre_kit_track REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_t_update();
CREATE TRIGGER grow_selection_reset AFTER TRUNCATE ON public.the_music_tree_genre_kit_track FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_reset();
CREATE TRIGGER grow_selection_t_delete AFTER DELETE ON public.the_music_tree_genre_kit_track REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_t_delete();
CREATE TRIGGER grow_selection_t_insert AFTER INSERT ON public.the_music_tree_genre_kit_track REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_t_insert();
CREATE TRIGGER grow_selection_t_update AFTER UPDATE ON public.the_music_tree_genre_kit_track REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_t_update();
CREATE TRIGGER lock_genre_membership_sources BEFORE INSERT OR DELETE OR UPDATE OF uuid, user_id OR TRUNCATE ON public.the_music_tree_genre_kit_track FOR EACH STATEMENT EXECUTE FUNCTION lock_genre_membership_sources();
CREATE TRIGGER rebuild_genre_catalogue_counts AFTER TRUNCATE ON public.the_music_tree_genre_kit_track FOR EACH STATEMENT EXECUTE FUNCTION rebuild_genre_catalogue_counts();
CREATE TRIGGER rebuild_genre_membership_counts AFTER TRUNCATE ON public.the_music_tree_genre_kit_track FOR EACH STATEMENT EXECUTE FUNCTION rebuild_genre_membership_counts();
CREATE TRIGGER selection_source_begin BEFORE INSERT OR DELETE OR UPDATE OF uuid, user_id ON public.the_music_tree_genre_kit_track FOR EACH STATEMENT EXECUTE FUNCTION grow_selection_begin();
CREATE TRIGGER grow_artist_selection_begin BEFORE INSERT OR DELETE OR UPDATE OF track_id, artist_id ON public.the_music_tree_genre_kit_track_artists FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_begin();
CREATE TRIGGER grow_artist_selection_c_delete AFTER DELETE ON public.the_music_tree_genre_kit_track_artists REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_c_delete();
CREATE TRIGGER grow_artist_selection_c_insert AFTER INSERT ON public.the_music_tree_genre_kit_track_artists REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_c_insert();
CREATE TRIGGER grow_artist_selection_c_update AFTER UPDATE ON public.the_music_tree_genre_kit_track_artists REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_c_update();
CREATE TRIGGER grow_artist_selection_gate BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_track_artists FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_gate();
CREATE TRIGGER grow_artist_selection_reset AFTER TRUNCATE ON public.the_music_tree_genre_kit_track_artists FOR EACH STATEMENT EXECUTE FUNCTION grow_artist_selection_reset();
CREATE TRIGGER bump_genre_tree_version AFTER INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_track_playlist_rel FOR EACH STATEMENT EXECUTE FUNCTION bump_genre_tree_version();
CREATE TRIGGER fill_rel_genre_from_track BEFORE INSERT ON public.the_music_tree_genre_kit_track_playlist_rel FOR EACH ROW WHEN ((new.genre_id IS NULL)) EXECUTE FUNCTION fill_rel_genre_from_track();
CREATE TRIGGER genre_membership_r_delete AFTER DELETE ON public.the_music_tree_genre_kit_track_playlist_rel REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_r_delete();
CREATE TRIGGER genre_membership_r_insert AFTER INSERT ON public.the_music_tree_genre_kit_track_playlist_rel REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_r_insert();
CREATE TRIGGER genre_membership_r_update AFTER UPDATE ON public.the_music_tree_genre_kit_track_playlist_rel REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION genre_membership_r_update();
CREATE TRIGGER lock_genre_membership_sources BEFORE INSERT OR DELETE OR UPDATE OR TRUNCATE ON public.the_music_tree_genre_kit_track_playlist_rel FOR EACH STATEMENT EXECUTE FUNCTION lock_genre_membership_sources();
CREATE TRIGGER rebuild_genre_membership_counts AFTER TRUNCATE ON public.the_music_tree_genre_kit_track_playlist_rel FOR EACH STATEMENT EXECUTE FUNCTION rebuild_genre_membership_counts();
CREATE TRIGGER views_count_rel_delete AFTER DELETE ON public.the_music_tree_genre_kit_track_playlist_rel REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT EXECUTE FUNCTION views_count_rel_delete();
CREATE TRIGGER views_count_rel_insert AFTER INSERT ON public.the_music_tree_genre_kit_track_playlist_rel REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION views_count_rel_insert();
CREATE TRIGGER views_count_rel_truncate AFTER TRUNCATE ON public.the_music_tree_genre_kit_track_playlist_rel FOR EACH STATEMENT EXECUTE FUNCTION views_count_rel_truncate();
