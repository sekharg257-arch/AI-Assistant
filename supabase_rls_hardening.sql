-- Project Sprite Supabase Row Level Security (RLS) Hardening Migration
-- Execute in Supabase SQL Editor and rotate any previously exposed API keys.

-- 1. Ensure target tables exist cleanly before hardening
CREATE TABLE IF NOT EXISTS public.sprite_memories (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID DEFAULT auth.uid(),
    entity_key TEXT UNIQUE NOT NULL,
    category TEXT NOT NULL DEFAULT 'memory',
    payload_enc TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.contacts (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID DEFAULT auth.uid(),
    contact_key TEXT UNIQUE NOT NULL,
    payload_enc TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.lists (
    id BIGSERIAL PRIMARY KEY,
    user_id UUID DEFAULT auth.uid(),
    list_name TEXT NOT NULL DEFAULT 'default',
    payload_enc TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Enable mandatory Row Level Security across all synced tables
ALTER TABLE public.sprite_memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.contacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.lists ENABLE ROW LEVEL SECURITY;

-- 3. Revoke broad anonymous/public privileges
REVOKE ALL ON TABLE public.sprite_memories FROM anon, PUBLIC;
REVOKE ALL ON TABLE public.contacts FROM anon, PUBLIC;
REVOKE ALL ON TABLE public.lists FROM anon, PUBLIC;

-- 4. Enforce per-user auth.uid() policies for authenticated clients (and backend service_role)
DROP POLICY IF EXISTS "sprite_memories_owner_policy" ON public.sprite_memories;
CREATE POLICY "sprite_memories_owner_policy"
    ON public.sprite_memories
    FOR ALL
    TO authenticated
    USING (auth.uid() = user_id)
    WITH CHECK (auth.uid() = user_id);

DROP POLICY IF EXISTS "contacts_owner_policy" ON public.contacts;
CREATE POLICY "contacts_owner_policy"
    ON public.contacts
    FOR ALL
    TO authenticated
    USING (auth.uid() = user_id)
    WITH CHECK (auth.uid() = user_id);

DROP POLICY IF EXISTS "lists_owner_policy" ON public.lists;
CREATE POLICY "lists_owner_policy"
    ON public.lists
    FOR ALL
    TO authenticated
    USING (auth.uid() = user_id)
    WITH CHECK (auth.uid() = user_id);

-- Service role retains backend administrative bypass automatically in Supabase;
-- explicitly grant authenticated table access constrained by the policies above.
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.sprite_memories TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.contacts TO authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.lists TO authenticated;
