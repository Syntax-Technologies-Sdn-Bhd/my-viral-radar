-- ============================================================
-- 爆款雷达 · 员工登录锁(只要跑一次,重复跑也安全,不会删数据)
--
-- 跑完之后:
--   · 没登录的人(只拿到网址/公开 key)什么数据都读不到
--   · 用老板开的账号登录的员工:可以看帖子 + 改「状态」这一列
--   · 网页数据存在 dashboard_snapshot 表,只有登录的员工能读
--
-- 在 Supabase → SQL Editor 整段粘贴 → Run,看到 Success 即可。
-- ============================================================

-- 网页要显示的数据(每次 Deploy Dashboard 自动更新这一行)
create table if not exists dashboard_snapshot (
  id         int primary key default 1 check (id = 1),
  payload    jsonb not null,
  updated_at timestamptz default now()
);

alter table posts              enable row level security;
alter table competitors        enable row level security;
alter table dashboard_snapshot enable row level security;

-- 公开 key(anon)= 没登录的人:全部收回
revoke all on posts              from anon;
revoke all on competitors        from anon;
revoke all on dashboard_snapshot from anon;

-- 登录的员工(authenticated):只给需要的
revoke all on posts              from authenticated;
revoke all on competitors        from authenticated;
revoke all on dashboard_snapshot from authenticated;
grant select           on posts              to authenticated;
grant update (status)  on posts              to authenticated;
grant select           on dashboard_snapshot to authenticated;

-- 拆掉旧的「公开可读」规则
drop policy if exists "anon read posts"    on posts;
drop policy if exists "anon update status" on posts;

drop policy if exists "staff read posts"    on posts;
drop policy if exists "staff update status" on posts;
drop policy if exists "staff read snapshot" on dashboard_snapshot;
create policy "staff read posts"    on posts              for select to authenticated using (true);
create policy "staff update status" on posts              for update to authenticated using (true) with check (true);
create policy "staff read snapshot" on dashboard_snapshot for select to authenticated using (true);

-- 「忘记密码」用:先确认这个邮箱是不是员工账号,再寄重设邮件。
-- 只回答 是/不是,不会给出任何其他资料(名字、密码、帖子都拿不到)。
create or replace function public.staff_email_exists(p_email text)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from auth.users u
    where lower(u.email) = lower(trim(p_email))
      and u.deleted_at is null
      and (u.banned_until is null or u.banned_until < now())
  );
$$;
revoke all on function public.staff_email_exists(text) from public, anon, authenticated;
grant execute on function public.staff_email_exists(text) to anon, authenticated;

-- ⚠️ 「登录的员工」= Supabase 里有账号的人。所以一定要到
--    Authentication → Sign In / Providers 把 "Allow new users to sign up" 关掉,
--    不然陌生人可以自己注册。步骤见 STAFF_LOGIN.md
