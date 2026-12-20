-- Oracle-side database "neo": heavy per-recipient data
create table if not exists campaigns (
  id text primary key,
  channel text not null,          -- email | whatsapp
  program text not null,          -- neovarsity | iitr
  title text, status text, start_at timestamptz, total_count int,
  subject text, template_name text, cta_links jsonb,
  updated_at timestamptz default now()
);
create table if not exists events (
  channel text not null,
  campaign_id text not null,
  email text not null,            -- WebEngage user_id
  message_status text,
  sent_at timestamptz, delivered_at timestamptz,
  open_count int default 0, last_open_at timestamptz,   -- WhatsApp: open = read
  click_count int default 0, last_click_at timestamptz,
  conversions int default 0,
  fetched_at timestamptz default now(),
  primary key (channel, campaign_id, email)
);
create index if not exists events_email on events (email);
create index if not exists events_sent on events (sent_at);

-- one row per person per campaign, with a plain-English outcome
create or replace view v_engagement as
select e.*, c.program, c.title as campaign, c.start_at,
  case
    when e.click_count > 0 then 'clicked'
    when e.open_count > 0 then 'opened_not_clicked'
    when e.message_status ilike any (array['unsub%','bounc%','fail%','undeliver%','error%']) then 'not_delivered'
    when e.delivered_at is not null or e.message_status ilike any (array['deliver%','read%']) then 'ignored'
    else 'sent_only'      -- queued / sent, delivery never confirmed
  end as outcome
from events e left join campaigns c on c.id = e.campaign_id;

-- per-campaign summary (pushed to Supabase daily)
create or replace view v_campaign_engagement as
select channel, campaign_id, max(program) program,
  count(*) recipients,
  count(*) filter (where outcome not in ('not_delivered', 'sent_only')) delivered,
  count(*) filter (where open_count > 0) opened,
  count(*) filter (where click_count > 0) clicked,
  count(*) filter (where outcome = 'opened_not_clicked') opened_not_clicked,
  count(*) filter (where outcome = 'ignored') ignored,
  count(*) filter (where outcome = 'not_delivered') not_delivered
from v_engagement group by channel, campaign_id;
