-- ============================================================
-- 爆款雷达 · Supabase 建表
--
-- ✅ 这版可以安全重复跑:不会删任何数据。
--    (旧版第一行是 drop table,重跑一次 = 所有帖子/转录/AI拆解/状态全没)
--
-- 在 Supabase → SQL Editor 整段粘贴 → Run,看到 Success 即可。
-- ============================================================

-- ---------- 爆款帖子 ----------
create table if not exists posts (
  id              bigint generated always as identity primary key,
  post_id         text unique not null,
  tracker         text not null default 'IG',
  competitor      text,
  caption         text,
  transcript      text,                            -- 视频口播稿(自动转录)
  ai_breakdown    text,                            -- AI 拆解(自动生成)
  my_script       text,                            -- 我的改写口播稿(AI 按 brand_voice.md 改写,可直接拍)
  post_type       text,
  likes           integer default 0,
  comments        integer default 0,
  followers       integer default 0,
  engagement_rate numeric generated always as
      ((likes + comments)::numeric / nullif(followers, 0)) stored,
  viral_score     numeric generated always as
      (round((greatest(likes, 0) + comments * 3)::numeric / nullif(followers, 0) * 100, 2)) stored,
  post_date       date,
  post_url        text,
  thumbnail_url   text,
  video_url       text,
  hashtags        text,
  is_video        boolean default false,
  status          text default '未处理',            -- 未处理/拍摄中/已处理/跳过
  last_synced     date,
  created_at      timestamptz default now()
);

-- ---------- 竞对名单(自助管理:加行=追踪,取消active=停) ----------
create table if not exists competitors (
  id         bigint generated always as identity primary key,
  username   text not null,
  tracker    text not null default 'IG',
  active     boolean default true,
  notes      text,
  created_at timestamptz default now()
);

-- ============================================================
-- 数据清洗 + 约束(老版本升级上来的会用到,新装的跑了也没副作用)
-- ============================================================

-- 竞对账号名规范化:去掉 @ 和前后空格
update competitors
   set username = ltrim(btrim(username), '@')
 where username <> ltrim(btrim(username), '@');

-- 去掉重复竞对(重复 = sync 时同一个账号抓两次 = Apify 双倍花钱)
delete from competitors a
 using competitors b
 where a.id > b.id
   and lower(a.username) = lower(b.username)
   and a.tracker = b.tracker;

-- 以后插不进重复的了
create unique index if not exists competitors_username_uniq
    on competitors (lower(username), tracker);

-- 老版本升级:补上「我的稿」这一列(新装的已经有了,重跑没副作用)
alter table posts add column if not exists my_script text;

-- status 白名单:员工能改这一列,锁死只能是这 4 个值
update posts set status = '未处理'
 where status is null or status not in ('未处理', '拍摄中', '已处理', '跳过');

alter table posts drop constraint if exists posts_status_chk;
alter table posts add  constraint posts_status_chk
      check (status in ('未处理', '拍摄中', '已处理', '跳过'));

create index if not exists posts_status_idx     on posts (status);
create index if not exists posts_score_idx      on posts (viral_score desc nulls last);
create index if not exists posts_competitor_idx on posts (competitor);
create index if not exists posts_synced_idx     on posts (last_synced);

-- ============================================================
-- 安全锁(关键!):没登录的人(公开 key)什么都读不到;
-- 只有老板在 Supabase 开了账号的员工,登录后能读帖子 + 改 status 一列。
-- (内容和 staff_login.sql 一样;老用户只要跑 staff_login.sql 就好)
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

-- ============================================================
-- ↓↓↓ 全篇只有这 5 行要改:换成你要追踪的竞对 IG 账号 ↓↓↓
--
--   只要账号名,不要 @,不要链接
--   ✅ nike        ❌ @nike        ❌ instagram.com/nike
--
--   想追踪更多?复制其中一行、改账号名即可(建议 8-15 个)
--   重复跑不会报错,也不会产生重复竞对
-- ============================================================
insert into competitors (username, tracker, active) values
  ('换成竞对1', 'IG', true),
  ('换成竞对2', 'IG', true),
  ('换成竞对3', 'IG', true),
  ('换成竞对4', 'IG', true),
  ('换成竞对5', 'IG', true)
on conflict do nothing;
