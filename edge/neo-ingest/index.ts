import { createClient } from "jsr:@supabase/supabase-js@2";
const TOKEN = Deno.env.get("INGEST_TOKEN")!;  // set as a Supabase function secret
const sb = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!);
const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "content-type, x-ingest-token", "Access-Control-Allow-Methods": "POST, OPTIONS" };
const TABLES: Record<string, string> = {
  campaigns: "id", campaign_variations: "campaign_id,variation_id", learner_campaign_events: "campaign_id,email",
  campaign_engagement: "channel,campaign_id", learners: "email",
};
const READS: Record<string, string> = { recent_click_pairs: "v_recent_click_pairs", marked_pairs: "v_marked_pairs", wa_click_times: "v_wa_click_times" };
const J = (o: unknown, s = 200) => new Response(JSON.stringify(o), { status: s, headers: { ...cors, "content-type": "application/json" } });
Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  if (req.headers.get("x-ingest-token") !== TOKEN) return new Response("forbidden", { status: 403, headers: cors });
  try {
    const body: any = await req.json();
    if (body.run_start) {  // a bot started: {bot, scheduled_for?, details?}
      const { data, error } = await sb.from("bot_runs").insert({ bot: body.run_start.bot, scheduled_for: body.run_start.scheduled_for || null,
        details: body.run_start.details || {}, status: "running" }).select("id").single();
      return error ? J({ error: error.message }, 500) : J({ ok: true, id: data.id });
    }
    if (body.run_end) {  // a bot finished: {id, status, summary, details}
      const r = body.run_end;
      const { data: row } = await sb.from("bot_runs").select("started_at").eq("id", r.id).single();
      const dur = row ? Math.round((Date.now() - Date.parse(row.started_at)) / 1000) : null;
      const { error } = await sb.from("bot_runs").update({ status: r.status, summary: r.summary || null, details: r.details || {},
        finished_at: new Date().toISOString(), duration_s: dur }).eq("id", r.id);
      return error ? J({ error: error.message }, 500) : J({ ok: true });
    }
    if (Array.isArray(body.runs_backfill)) {
      const { error } = await sb.from("bot_runs").insert(body.runs_backfill);
      return error ? J({ error: error.message }, 500) : J({ ok: true, n: body.runs_backfill.length });
    }
    if (body.export_counts) {  // move to Oracle: {campaign_id: rows}
      const { data, error } = await sb.rpc("export_campaign_counts");
      return error ? J({ error: error.message }, 500) : J({ counts: data || {} });
    }
    if (body.export_campaign) {  // move to Oracle: one campaign's per-recipient rows
      const { data, error } = await sb.rpc("export_campaign_events", { cid: String(body.export_campaign) });
      return error ? J({ error: error.message }, 500) : J({ rows: data || [] });
    }
    if (body.purge_campaigns) {  // after Oracle has a verified copy: drop these campaigns' per-recipient rows here
      const ids = body.purge_campaigns as string[];
      const { error, count } = await sb.from("learner_campaign_events").delete({ count: "exact" }).in("campaign_id", ids);
      return error ? J({ error: error.message }, 500) : J({ ok: true, deleted: count });
    }
    if (body.read) {
      const v = READS[body.read]; if (!v) return J({ error: "bad read" }, 400);
      let q: any = sb.from(v).select("*");
      if (Array.isArray(body.campaign_ids) && body.campaign_ids.length) q = q.in("campaign_id", body.campaign_ids);
      const { data, error } = await q.range(body.from || 0, (body.from || 0) + 999);
      return error ? J({ error: error.message }, 500) : J({ rows: data });
    }
    if (body.rpc === "refresh_learners") {
      const { data, error } = await sb.rpc("refresh_learners", { as_of: new Date().toISOString() });
      return error ? J({ error: error.message }, 500) : J({ ok: true, result: data });
    }
    if (body.snapshot) {
      const { error } = await sb.from("snapshots").insert({ kind: body.snapshot.kind, payload: body.snapshot.payload });
      return error ? J({ error: error.message }, 500) : J({ ok: true });
    }
    if (Array.isArray(body.remark)) {
      // a CRM activity was re-created: point the existing marked row at the new activity, or insert one
      let updated = 0, inserted = 0;
      for (const r of body.remark) {
        const { data: ex, error: e1 } = await sb.from("crm_activity_log").select("id, remarks, crm_activity_uuid")
          .ilike("email", r.email).eq("campaign_id", r.campaign_id).eq("channel", r.channel)
          .eq("crm_activity_marked", true).or("is_test.is.null,is_test.eq.false").limit(1);
        if (e1) return J({ error: e1.message }, 500);
        if (ex && ex.length) {
          const old = ex[0];
          const { error } = await sb.from("crm_activity_log").update({ crm_activity_uuid: r.crm_activity_uuid,
            remarks: (old.remarks || "") + `; ${r.note} (original activity ${old.crm_activity_uuid || "?"} was missing in CRM)` }).eq("id", old.id);
          if (error) return J({ error: error.message }, 500);
          updated++;
        } else {
          const { error } = await sb.from("crm_activity_log").insert(r.row);
          if (error) return J({ error: error.message }, 500);
          inserted++;
        }
      }
      return J({ ok: true, updated, inserted });
    }
    if (body.log) {
      const { error } = await sb.from("crm_activity_log").insert(body.log);
      return error ? J({ error: error.message }, 500) : J({ ok: true, n: body.log.length });
    }
    let { table, rows } = body;
    if (table === "events_tuples") {
      const m = new Map();
      for (const r of rows) m.set(r[0] + "|" + r[1], { campaign_id: r[0], email: r[1], message_status: r[2], sent_at: r[3], delivered_at: r[4], open_count: r[5] || 0, last_open_at: r[6], click_count: r[7] || 0, last_click_at: r[8] });
      rows = [...m.values()]; table = "learner_campaign_events";
    }
    if (!TABLES[table] || !Array.isArray(rows)) return J({ error: "bad table" }, 400);
    for (let i = 0; i < rows.length; i += 2000) {
      const { error } = await sb.from(table).upsert(rows.slice(i, i + 2000), { onConflict: TABLES[table] });
      if (error) return J({ error: error.message, at: i }, 500);
    }
    await sb.from("ingest_runs").insert({ kind: table, rows: rows.length });
    return J({ ok: true, n: rows.length });
  } catch (e) { return J({ error: String(e) }, 500); }
});
