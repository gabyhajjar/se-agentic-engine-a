"""Synthetic pilot dataset for the ten-engine portfolio. ALL DATA IS FICTIONAL.

Anchor date for the demo story: 2026-07-06 (rows are staged so the SLA rules
have something to catch on that day — see verify_pilot_data.py --triggers).

Cross-link map (the "golden thread" rows):
  idea 2  -> internal deal 6 -> promoted to SFDC deal 006UAE00111ALN   (full three-tier trace)
  idea 3  -> SFDC deal 006UAE00102ABQ                                   (direct conversion)
  idea 1  -> SFDC deal 006UAE00118ATU (closed won)                      (creation-to-win)
  idea 7  -> internal deal 5                                            (idea-to-internal)
  TAC 697201455 (sev1, stalling) -> deal 006UAE00101AAK                 (deal at risk)

v0.3 golden threads (engine expansion, 2026-07-06):
  TAC 697190870 -> feedback 1 -> partner gap 1 -> enablement session 2  (the 3→2 loop, now
                                                                          closable to a tracked gap)
  invite 1 (EVT-101) -> capture 1 -> idea 12                            (invite → capture → idea:
                                                                          the full events funnel)
  win story 1 -> AST-104 + deal 006UAE00118ATU                          (win story reuses assets,
                                                                          feeds Engine 6's wins wall)
  pack 2 -> EVT-101 booth (pack_usage 2) -> idea 12                     (vertical pack influence
                                                                          on pipeline creation)
  CMTY-001 session 3 (presenter MBR-101) -> idea 6                      (community pull-through
                                                                          to funnel creation)
"""
import os
from datetime import date, datetime, timedelta

# ── Anchor-relative dates (2026-07-20) ────────────────────────────────────────
# Every date in this file was authored against the original anchor 2026-07-06.
# D(y, m, d) re-bases that literal onto the RUNTIME anchor, so regenerating the
# workbooks on demo day makes every staged age/overdue/deadline true again
# ("prepare for the demo"). Override with PILOT_ANCHOR=YYYY-MM-DD for a fixed
# story (e.g. tests); default is today.
_BASE = date(2026, 7, 6)
ANCHOR = (date.fromisoformat(os.environ["PILOT_ANCHOR"])
          if os.environ.get("PILOT_ANCHOR") else date.today())


def D(y: int, m: int, d: int) -> date:
    """The authored literal date, shifted so _BASE lands on ANCHOR."""
    return ANCHOR + (date(y, m, d) - _BASE)


def T(hours_ago: float) -> datetime:
    """Naive LOCAL (INGEST_LOCAL_TZ = Asia/Dubai) timestamp N hours before
    generation time — for the hour-scale TAC beats ('escalated to P1 12 hours
    ago'). Excel cells cannot carry a timezone; the ingester interprets naive
    workbook datetimes in INGEST_LOCAL_TZ, so the stamps must be written in
    that zone or the stored UTC (and every computed age) skews by the offset."""
    from zoneinfo import ZoneInfo

    local_now = datetime.now(ZoneInfo("Asia/Dubai")).replace(tzinfo=None)
    return (local_now - timedelta(hours=hours_ago)).replace(microsecond=0, second=0)


TODAY = ANCHOR

# People (fictional cast; remap to real team emails in the admin portal later)
SE = {
    "rashid": "rashid.alfarsi@cisco.com",
    "lena": "lena.haddad@cisco.com",
    "vikram": "vikram.nair@cisco.com",
    "sara": "sara.mansour@cisco.com",
    # Daily Brief demo (2026-07-20): the REAL demo driver — the SE persona.
    # Rows owned by this email are what "your day" scopes to in the brief.
    "ghajjar": "ghajjar@cisco.com",
}
AM = {
    "tariq": "tariq.aziz@cisco.com",
    "nadia": "nadia.rahman@cisco.com",
    "james": "james.oconnor@cisco.com",
}
BE_LEAD = {
    "youssef": "youssef.karam@cisco.com",   # security
    "priya": "priya.menon@cisco.com",       # data_center
    "khalifa": "khalifa.said@cisco.com",    # enterprise_networking
}
CX = {"dana": "dana.ismail@cisco.com"}
MANAGER = {"hassan": "hassan.qasim@cisco.com"}

# Accounts: sav_id -> (name, vertical)
ACCOUNTS = {
    "204551": ("Al Noor Banking Group", "banking_finance"),
    "198230": ("Falcon Energy Holdings", "energy_oil_gas"),
    "305112": ("Oasis Health Network", "healthcare"),
    "287449": ("Crescent University", "education"),
    "412006": ("Pearl Coast Hospitality", "hospitality"),
    "356781": ("Al Bahr Logistics", "transport_logistics"),
    "390215": ("Desert Rose Retail", "retail"),
    "150342": ("Gulf Digital Authority", "government"),
    "275890": ("Meridian Utilities", "utilities"),
    "428117": ("Sandstone Properties", "real_estate_construction"),
    # Daily Brief demo cast (2026-07-20) — all fictional:
    "233212": ("Al Noor Technologies", "telco_service_provider"),
    "612001": ("Bank Alpha", "banking_finance"),
    "618377": ("Retail Co", "retail"),
}

PARTNERS = ["Al Dhafra Technologies", "NexusWave IT", "BlueSummit Networks", "Orbit Integration"]

def _acct(sav):
    return ACCOUNTS[sav][0]

# ---------------------------------------------------------------------------
# funnel — SFDC mirror (dicts keyed by internal column name)
# ---------------------------------------------------------------------------
FUNNEL = [
    dict(deal_id="006UAE00101AAK", sav_id="204551", opportunity_name="Core Network Refresh — DC East",
         stage="4_negotiation", forecast_category="commit", amount_usd=1850000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 20), am_email=AM["tariq"], se_email=SE["rashid"],
         be_tags="enterprise_networking; data_center", partner_names="Al Dhafra Technologies",
         vertical="banking_finance", source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3),
         notes="LOI expected after failover demo"),
    dict(deal_id="006UAE00102ABQ", sav_id="204551", opportunity_name="SOC Modernization Phase 1",
         stage="3_proposal", forecast_category="upside", amount_usd=920000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 25), am_email=AM["tariq"], se_email=SE["rashid"],
         be_tags="security", partner_names="NexusWave IT", vertical="banking_finance",
         source_creation_idea_id=3, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00103ACD", sav_id="198230", opportunity_name="OT Segmentation Rollout",
         stage="2_qualification", forecast_category="pipeline", amount_usd=640000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 9, 15), am_email=AM["nadia"], se_email=SE["lena"],
         be_tags="security; iot_industrial", partner_names="Orbit Integration", vertical="energy_oil_gas",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00104ADF", sav_id="198230", opportunity_name="Refinery Edge Compute",
         stage="3_proposal", forecast_category="upside", amount_usd=1200000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 10, 1), am_email=AM["nadia"], se_email=SE["lena"],
         be_tags="data_center; iot_industrial", partner_names=None, vertical="energy_oil_gas",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00105AEG", sav_id="305112", opportunity_name="Hospital Campus Wi-Fi 7",
         stage="4_negotiation", forecast_category="commit", amount_usd=780000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 18), am_email=AM["james"], se_email=SE["sara"],
         be_tags="enterprise_networking", partner_names="BlueSummit Networks", vertical="healthcare",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00106AFH", sav_id="305112", opportunity_name="Clinical Collab Suite",
         stage="1_prospect", forecast_category="pipeline", amount_usd=310000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 10, 20), am_email=AM["james"], se_email=SE["sara"],
         be_tags="collaboration", partner_names=None, vertical="healthcare",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00107AGJ", sav_id="287449", opportunity_name="Smart Campus Backbone",
         stage="3_proposal", forecast_category="commit", amount_usd=1680000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 28), am_email=AM["nadia"], se_email=SE["vikram"],
         be_tags="enterprise_networking; observability", partner_names="Al Dhafra Technologies",
         vertical="education", source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00108AHK", sav_id="356781", opportunity_name="Port Logistics IoT Mesh",
         stage="2_qualification", forecast_category="upside", amount_usd=560000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 9, 30), am_email=AM["james"], se_email=SE["vikram"],
         be_tags="iot_industrial; enterprise_networking", partner_names="Orbit Integration",
         vertical="transport_logistics", source_creation_idea_id=None,
         sfdc_last_refresh=D(2026, 7, 3), notes="Crane connectivity TAC case being watched"),
    dict(deal_id="006UAE00109AJL", sav_id="390215", opportunity_name="Retail SD-WAN 120 Sites",
         stage="4_negotiation", forecast_category="commit", amount_usd=990000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 22), am_email=AM["tariq"], se_email=SE["lena"],
         be_tags="enterprise_networking", partner_names="NexusWave IT", vertical="retail",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00110AKM", sav_id="150342", opportunity_name="Gov Cloud Security Zone",
         stage="3_proposal", forecast_category="upside", amount_usd=2300000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 8, 30), am_email=AM["nadia"], se_email=SE["rashid"],
         be_tags="security; data_center", partner_names=None, vertical="government",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00111ALN", sav_id="275890", opportunity_name="Grid Substation Monitoring",
         stage="2_qualification", forecast_category="pipeline", amount_usd=470000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 9, 10), am_email=AM["james"], se_email=SE["lena"],
         be_tags="iot_industrial; observability", partner_names="Orbit Integration", vertical="utilities",
         source_creation_idea_id=2, sfdc_last_refresh=D(2026, 7, 3),
         notes="Promoted from internal funnel #6"),
    dict(deal_id="006UAE00112AMP", sav_id="428117", opportunity_name="HQ Tower Network + Collab",
         stage="3_proposal", forecast_category="upside", amount_usd=680000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 30), am_email=AM["tariq"], se_email=SE["sara"],
         be_tags="enterprise_networking; collaboration", partner_names="BlueSummit Networks",
         vertical="real_estate_construction", source_creation_idea_id=None,
         sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00113ANQ", sav_id="412006", opportunity_name="Resort Guest Experience Wi-Fi",
         stage="5_closed_won", forecast_category="closed", amount_usd=540000, fiscal_quarter="FY26Q3",
         close_date=D(2026, 4, 12), am_email=AM["tariq"], se_email=SE["sara"],
         be_tags="enterprise_networking", partner_names="BlueSummit Networks", vertical="hospitality",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00114APR", sav_id="204551", opportunity_name="Branch Refresh Wave 2",
         stage="5_closed_won", forecast_category="closed", amount_usd=1150000, fiscal_quarter="FY26Q3",
         close_date=D(2026, 3, 28), am_email=AM["tariq"], se_email=SE["rashid"],
         be_tags="enterprise_networking", partner_names="Al Dhafra Technologies",
         vertical="banking_finance", source_creation_idea_id=None,
         sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00115AQS", sav_id="390215", opportunity_name="Warehouse Automation Net",
         stage="6_closed_lost", forecast_category="closed", amount_usd=420000, fiscal_quarter="FY26Q3",
         close_date=D(2026, 4, 2), am_email=AM["tariq"], se_email=SE["lena"],
         be_tags="iot_industrial", partner_names=None, vertical="retail",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3),
         notes="Lost on price to regional integrator"),
    dict(deal_id="006UAE00116ART", sav_id="287449", opportunity_name="Research DC Fabric",
         stage="2_qualification", forecast_category="pipeline", amount_usd=830000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 10, 5), am_email=AM["nadia"], se_email=SE["vikram"],
         be_tags="data_center", partner_names=None, vertical="education",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00117AST", sav_id="150342", opportunity_name="Citizen Services Contact Center",
         stage="1_prospect", forecast_category="pipeline", amount_usd=390000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 10, 25), am_email=AM["nadia"], se_email=SE["rashid"],
         be_tags="collaboration", partner_names=None, vertical="government",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00118ATU", sav_id="198230", opportunity_name="Cyber Range for OT Team",
         stage="5_closed_won", forecast_category="closed", amount_usd=260000, fiscal_quarter="FY26Q3",
         close_date=D(2026, 4, 20), am_email=AM["nadia"], se_email=SE["lena"],
         be_tags="security", partner_names="NexusWave IT", vertical="energy_oil_gas",
         source_creation_idea_id=1, sfdc_last_refresh=D(2026, 7, 3),
         notes="Born from funnel-creation idea #1"),
    dict(deal_id="006UAE00119AUV", sav_id="305112", opportunity_name="Medical IoT Visibility",
         stage="2_qualification", forecast_category="upside", amount_usd=450000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 24), am_email=AM["james"], se_email=SE["sara"],
         be_tags="iot_industrial; security", partner_names="BlueSummit Networks", vertical="healthcare",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    dict(deal_id="006UAE00120AVW", sav_id="275890", opportunity_name="HQ Campus Refresh",
         stage="3_proposal", forecast_category="pipeline", amount_usd=720000, fiscal_quarter="FY27Q1",
         close_date=D(2026, 9, 20), am_email=AM["james"], se_email=SE["lena"],
         be_tags="enterprise_networking", partner_names=None, vertical="utilities",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3), notes=None),
    # ── Daily Brief demo deals (2026-07-20), both owned by the demo SE ──────
    # Upside sums for FY26Q4: 920k + 680k + 450k + 150k + 1,000k = 3.20M.
    dict(deal_id="321432", sav_id="233212", opportunity_name="Multicloud Defense",
         stage="3_proposal", forecast_category="upside", amount_usd=150000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 26), am_email=AM["tariq"], se_email=SE["ghajjar"],
         be_tags="security", partner_names="Orbit Integration", vertical="telco_service_provider",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3),
         notes="Cloud edge security expansion for the container platform team",
         risk_flag=True,
         risk_reason="Partner gap in technology — Orbit Integration has no Multicloud Defense implementation capability (gap #11)"),
    dict(deal_id="34234", sav_id="618377", opportunity_name="LAN Modernization",
         stage="3_proposal", forecast_category="upside", amount_usd=1000000, fiscal_quarter="FY26Q4",
         close_date=D(2026, 7, 29), am_email=AM["tariq"], se_email=SE["ghajjar"],
         be_tags="enterprise_networking", partner_names="NexusWave IT", vertical="retail",
         source_creation_idea_id=None, sfdc_last_refresh=D(2026, 7, 3),
         notes="120-store LAN refresh; hinges on wireless stability confidence",
         risk_flag=True,
         risk_reason="TAC case SR 7009877 open >90 days — customer dissatisfaction risk"),
]
for _r in FUNNEL:
    _r["account_name"] = _acct(_r["sav_id"])

# ---------------------------------------------------------------------------
# internal_funnel — the team's non-SFDC book of record
# ---------------------------------------------------------------------------
INTERNAL_FUNNEL = [
    dict(internal_deal_id=1, created_date=D(2026, 5, 12), sav_id="204551",
         opportunity_name="ATM Network Micro-Segmentation", stage="2_qualification",
         forecast_category="upside", est_amount_usd=350000, target_quarter="FY27Q1",
         est_close_date=D(2026, 9, 30), am_email=AM["tariq"], se_email=SE["rashid"],
         be_tags="security", partner_names="Al Dhafra Technologies", vertical="banking_finance",
         source_creation_idea_id=None, next_step="Security workshop with infra team",
         next_step_due=D(2026, 7, 8), status="active", promoted_deal_id=None, notes=None),
    dict(internal_deal_id=2, created_date=D(2026, 6, 20), sav_id="412006",
         opportunity_name="Marina Property Digital Signage + Network", stage="1_prospect",
         forecast_category="pipeline", est_amount_usd=180000, target_quarter="FY27Q1",
         est_close_date=D(2026, 10, 15), am_email=AM["tariq"], se_email=SE["sara"],
         be_tags="enterprise_networking; collaboration", partner_names="BlueSummit Networks",
         vertical="hospitality", source_creation_idea_id=None, next_step="Site survey of marina property",
         next_step_due=D(2026, 7, 10), status="active", promoted_deal_id=None, notes=None),
    dict(internal_deal_id=3, created_date=D(2026, 5, 2), sav_id="356781",
         opportunity_name="Fleet Telemetry Backhaul", stage="3_proposal",
         forecast_category="upside", est_amount_usd=520000, target_quarter="FY26Q4",
         est_close_date=D(2026, 7, 29), am_email=AM["james"], se_email=SE["vikram"],
         be_tags="iot_industrial; service_provider", partner_names="Orbit Integration",
         vertical="transport_logistics", source_creation_idea_id=None,
         next_step="Pricing review with partner",
         next_step_due=D(2026, 6, 28),  # OVERDUE on 2026-07-06 -> stale-nudge demo
         status="active", promoted_deal_id=None, notes=None),
    dict(internal_deal_id=4, created_date=D(2026, 4, 18), sav_id="150342",
         opportunity_name="Digital ID Platform Network Layer", stage="2_qualification",
         forecast_category="pipeline", est_amount_usd=310000, target_quarter="FY27Q1",
         est_close_date=D(2026, 10, 30), am_email=AM["nadia"], se_email=SE["rashid"],
         be_tags="security; data_center", partner_names=None, vertical="government",
         source_creation_idea_id=None, next_step="Awaiting RFP scope confirmation",
         next_step_due=D(2026, 7, 15),
         status="active", promoted_deal_id=None,
         notes="Active 79 days -> unpromoted-review rule demo (>=30d)"),
    dict(internal_deal_id=5, created_date=D(2026, 6, 12), sav_id="287449",
         opportunity_name="Student Experience Analytics PoV", stage="2_qualification",
         forecast_category="upside", est_amount_usd=240000, target_quarter="FY27Q1",
         est_close_date=D(2026, 9, 25), am_email=AM["nadia"], se_email=SE["vikram"],
         be_tags="observability", partner_names=None, vertical="education",
         source_creation_idea_id=7, next_step="PoV success criteria sign-off",
         next_step_due=D(2026, 7, 7), status="active", promoted_deal_id=None, notes=None),
    dict(internal_deal_id=6, created_date=D(2026, 3, 15), sav_id="275890",
         opportunity_name="Grid Substation Monitoring (pre-SFDC)", stage="2_qualification",
         forecast_category="pipeline", est_amount_usd=450000, target_quarter="FY27Q1",
         est_close_date=D(2026, 9, 10), am_email=AM["james"], se_email=SE["lena"],
         be_tags="iot_industrial; observability", partner_names="Orbit Integration",
         vertical="utilities", source_creation_idea_id=2, next_step="Tracked in SFDC from here on",
         next_step_due=D(2026, 6, 15), status="promoted_to_sfdc",
         promoted_deal_id="006UAE00111ALN", notes="Full trace: idea 2 -> internal 6 -> SFDC deal"),
    dict(internal_deal_id=7, created_date=D(2026, 4, 2), sav_id="390215",
         opportunity_name="Pop-up Stores Instant Connectivity", stage="5_closed_won",
         forecast_category="closed", est_amount_usd=95000, target_quarter="FY26Q4",
         est_close_date=D(2026, 6, 10), am_email=AM["tariq"], se_email=SE["lena"],
         be_tags="enterprise_networking", partner_names="NexusWave IT", vertical="retail",
         source_creation_idea_id=None, next_step="Handover to partner delivery",
         next_step_due=D(2026, 6, 20), status="closed_won", promoted_deal_id=None,
         notes="Partner-led close; never entered SFDC"),
    dict(internal_deal_id=8, created_date=D(2026, 5, 25), sav_id="305112",
         opportunity_name="Telehealth Studio Buildout", stage="1_prospect",
         forecast_category=None, est_amount_usd=130000, target_quarter="FY27Q1",
         est_close_date=D(2026, 11, 1), am_email=AM["james"], se_email=SE["sara"],
         be_tags="collaboration", partner_names=None, vertical="healthcare",
         source_creation_idea_id=None, next_step="Revisit next budget cycle",
         next_step_due=D(2026, 9, 1), status="dropped", promoted_deal_id=None,
         notes="Budget frozen by CFO June 2026"),
]
for _r in INTERNAL_FUNNEL:
    _r["account_name"] = _acct(_r["sav_id"])

# ---------------------------------------------------------------------------
# funnel_creation — ideas
# ---------------------------------------------------------------------------
FUNNEL_CREATION = [
    dict(idea_id=1, created_date=D(2026, 2, 10), sav_id="198230", title="OT Cyber Range",
         value_hypothesis="Hands-on cyber range accelerates OT security buy-in and services attach",
         be_tags="security", partner_names="NexusWave IT", vertical="energy_oil_gas",
         est_value_usd=250000, target_quarter="FY26Q3", next_step="Closed won — handover complete",
         next_step_due=D(2026, 4, 25), owner_se_email=SE["lena"], owner_am_email=AM["nadia"],
         status="converted", converted_internal_deal_id=None, converted_deal_id="006UAE00118ATU",
         notes="Converted straight to SFDC and closed FY26Q3"),
    dict(idea_id=2, created_date=D(2026, 3, 1), sav_id="275890", title="Substation Monitoring Pilot",
         value_hypothesis="Real-time grid telemetry cuts outage MTTR and unlocks NERC-style compliance story",
         be_tags="iot_industrial; observability", partner_names="Orbit Integration", vertical="utilities",
         est_value_usd=400000, target_quarter="FY27Q1", next_step="Promoted to SFDC (006UAE00111ALN)",
         next_step_due=D(2026, 6, 10), owner_se_email=SE["lena"], owner_am_email=AM["james"],
         status="converted", converted_internal_deal_id=6, converted_deal_id=None,
         notes="Golden-thread row: idea -> internal 6 -> SFDC"),
    dict(idea_id=3, created_date=D(2026, 3, 20), sav_id="204551", title="SOC Modernization",
         value_hypothesis="Consolidated SOC tooling reduces analyst fatigue and license sprawl",
         be_tags="security", partner_names="NexusWave IT", vertical="banking_finance",
         est_value_usd=900000, target_quarter="FY26Q4", next_step="In proposal — tracked in SFDC",
         next_step_due=D(2026, 5, 15), owner_se_email=SE["rashid"], owner_am_email=AM["tariq"],
         status="converted", converted_internal_deal_id=None, converted_deal_id="006UAE00102ABQ",
         notes=None),
    dict(idea_id=4, created_date=D(2026, 5, 28), sav_id="287449", title="AI Lab Infrastructure",
         value_hypothesis="GPU cluster + non-blocking fabric positions us for the research funding wave",
         be_tags="ai_infrastructure; data_center", partner_names=None, vertical="education",
         est_value_usd=1500000, target_quarter="FY27Q2", next_step="Meet research dean re: grant timeline",
         next_step_due=D(2026, 7, 9), owner_se_email=SE["vikram"], owner_am_email=AM["nadia"],
         status="qualifying", converted_internal_deal_id=None, converted_deal_id=None, notes=None),
    dict(idea_id=5, created_date=D(2026, 6, 1), sav_id="428117", title="Smart Building Ops Center",
         value_hypothesis="Unified building telemetry lowers opex across the property portfolio",
         be_tags="iot_industrial; observability", partner_names="Al Dhafra Technologies",
         vertical="real_estate_construction", est_value_usd=380000, target_quarter="FY27Q1",
         next_step="Demo building dashboard to operations director",
         next_step_due=D(2026, 6, 25),  # OVERDUE on 2026-07-06 -> stale-idea demo
         owner_se_email=SE["sara"], owner_am_email=AM["tariq"], status="qualifying",
         converted_internal_deal_id=None, converted_deal_id=None, notes=None),
    dict(idea_id=6, created_date=D(2026, 6, 12), sav_id="150342", title="Zero Trust for Citizen Portals",
         value_hypothesis="ZTNA rollout de-risks the national portal expansion programme",
         be_tags="security", partner_names=None, vertical="government", est_value_usd=700000,
         target_quarter="FY27Q1", next_step="Whiteboard with security directorate",
         next_step_due=D(2026, 7, 6), owner_se_email=SE["rashid"], owner_am_email=AM["nadia"],
         status="qualifying", converted_internal_deal_id=None, converted_deal_id=None, notes=None),
    dict(idea_id=7, created_date=D(2026, 5, 15), sav_id="287449", title="Student Experience Analytics",
         value_hypothesis="Campus journey analytics strengthens the retention narrative for leadership",
         be_tags="observability", partner_names=None, vertical="education", est_value_usd=220000,
         target_quarter="FY27Q1", next_step="PoV scoped — tracked in internal funnel",
         next_step_due=D(2026, 6, 8), owner_se_email=SE["vikram"], owner_am_email=AM["nadia"],
         status="converted", converted_internal_deal_id=5, converted_deal_id=None, notes=None),
    dict(idea_id=8, created_date=D(2026, 6, 18), sav_id="356781", title="Cold Chain Monitoring",
         value_hypothesis="Reefer container telemetry becomes a new revenue line for the customer",
         be_tags="iot_industrial", partner_names="Orbit Integration", vertical="transport_logistics",
         est_value_usd=300000, target_quarter="FY27Q2", next_step="Qualify with operations GM at Q3 review",
         next_step_due=D(2026, 7, 21), owner_se_email=SE["vikram"], owner_am_email=AM["james"],
         status="idea", converted_internal_deal_id=None, converted_deal_id=None, notes=None),
    dict(idea_id=9, created_date=D(2026, 6, 22), sav_id="412006", title="Event Venue Network-as-a-Service",
         value_hypothesis="Recurring NaaS revenue beats one-off event buildouts for both sides",
         be_tags="enterprise_networking; service_provider", partner_names="BlueSummit Networks",
         vertical="hospitality", est_value_usd=260000, target_quarter="FY27Q2",
         next_step="Model pricing with partner", next_step_due=D(2026, 7, 12),
         owner_se_email=SE["sara"], owner_am_email=AM["tariq"], status="idea",
         converted_internal_deal_id=None, converted_deal_id=None, notes=None),
    dict(idea_id=10, created_date=D(2026, 4, 10), sav_id="390215", title="In-Store Analytics",
         value_hypothesis="Footfall analytics ties the network to a direct revenue story",
         be_tags="observability", partner_names="NexusWave IT", vertical="retail",
         est_value_usd=180000, target_quarter="FY27Q1", next_step="Revisit after seasonal trading review",
         next_step_due=D(2026, 8, 15), owner_se_email=SE["lena"], owner_am_email=AM["tariq"],
         status="parked", converted_internal_deal_id=None, converted_deal_id=None,
         notes="Customer priority shifted to warehouse loss prevention"),
    dict(idea_id=11, created_date=D(2026, 3, 5), sav_id="305112", title="Patient Flow RTLS",
         value_hypothesis="Real-time location tracking reduces ER wait times measurably",
         be_tags="iot_industrial", partner_names=None, vertical="healthcare", est_value_usd=350000,
         target_quarter="FY26Q4", next_step="None — clinical sponsor left the organisation",
         next_step_due=D(2026, 5, 30), owner_se_email=SE["sara"], owner_am_email=AM["james"],
         status="dropped", converted_internal_deal_id=None, converted_deal_id=None,
         notes="Revisit if the new COO engages"),
    dict(idea_id=12, created_date=D(2026, 6, 30), sav_id="198230", title="AI Ops for Refinery Network",
         value_hypothesis="Predictive network operations cuts unplanned refinery downtime",
         be_tags="ai_infrastructure; observability", partner_names=None, vertical="energy_oil_gas",
         est_value_usd=550000, target_quarter="FY27Q2",
         next_step="Follow up on Future Energy Forum booth conversation",
         next_step_due=D(2026, 7, 8), owner_se_email=SE["lena"], owner_am_email=AM["nadia"],
         status="idea", converted_internal_deal_id=None, converted_deal_id=None,
         notes="Captured at event — Engine 5 origin story"),
]
for _r in FUNNEL_CREATION:
    _r["account_name"] = _acct(_r["sav_id"])

# ---------------------------------------------------------------------------
# activities — intent-tagged touches (last ~8 weeks)
# ---------------------------------------------------------------------------
_A = [
    # (id, date, type, intent, sav, deal_id, internal_deal_id, idea_id, be_tags, partners, by, participants, asset, summary, outcome)
    (1,  D(2026, 7, 2), "demo", "stage_progress", "204551", "006UAE00101AAK", None, None,
     "enterprise_networking; data_center", "Al Dhafra Technologies", SE["rashid"],
     "IT Director, Network Ops Lead", "AST-101",
     "Final failover demo for DC East refresh", "Procurement to issue LOI this week"),
    (2,  D(2026, 7, 1), "workshop", "creation", "150342", None, None, 6,
     "security", None, SE["rashid"], "Security Directorate (4 pax)", None,
     "Zero-trust whiteboard for citizen portals", "Directorate asked for reference architecture"),
    (3,  D(2026, 6, 30), "customer_meeting", "stage_progress", "305112", "006UAE00105AEG", None, None,
     "enterprise_networking", "BlueSummit Networks", SE["sara"], "CIO, Facilities Head", None,
     "Contract terms walkthrough for campus Wi-Fi 7", "Legal review closing; signature targeted 14 Jul"),
    (4,  D(2026, 6, 28), "pov", "stage_progress", "287449", "006UAE00107AGJ", None, None,
     "enterprise_networking; observability", "Al Dhafra Technologies", SE["vikram"],
     "Dean of IT, Campus Ops", "AST-102",
     "Smart campus PoV wrap-up and results readout", "PoV success criteria met; proposal next"),
    (5,  D(2026, 6, 26), "whiteboard_session", "creation", "287449", None, None, 4,
     "ai_infrastructure; data_center", None, SE["vikram"], "Research Computing Lead", None,
     "AI lab fabric sizing session", "Dean meeting set for 9 Jul"),
    (6,  D(2026, 6, 25), "site_visit", "creation", "412006", None, 2, None,
     "enterprise_networking; collaboration", "BlueSummit Networks", SE["sara"],
     "Property GM, AV vendor", None,
     "Marina property walk-through for signage + network", "Survey booked for 10 Jul"),
    (7,  D(2026, 6, 24), "customer_meeting", "stage_progress", "390215", "006UAE00109AJL", None, None,
     "enterprise_networking", "NexusWave IT", SE["lena"], "Retail Ops Director", None,
     "SD-WAN rollout phasing for 120 sites", "Negotiation on support tier; close on track"),
    (8,  D(2026, 6, 23), "enablement_session", "learning", "204551", None, None, None,
     "security", None, BE_LEAD["youssef"], "Account SE team", None,
     "SOC sizing masterclass with security BE", "Sizing template adopted for SOC proposal"),
    (9,  D(2026, 6, 20), "demo", "stage_progress", "305112", "006UAE00119AUV", None, None,
     "iot_industrial; security", "BlueSummit Networks", SE["sara"], "Biomed Engineering Lead", None,
     "Medical IoT visibility demo on live segment", "Security team requested policy deep-dive"),
    (10, D(2026, 6, 19), "workshop", "creation", "356781", None, None, 8,
     "iot_industrial", "Orbit Integration", SE["vikram"], "Ops GM, Cold Chain Manager", None,
     "Cold chain telemetry discovery workshop", "GM wants business case at Q3 review"),
    (11, D(2026, 6, 18), "customer_meeting", "stage_progress", "150342", "006UAE00110AKM", None, None,
     "security; data_center", None, SE["rashid"], "Cloud Programme Director", None,
     "Gov cloud security zone architecture review", "Proposal v2 requested with segmentation detail"),
    (12, D(2026, 6, 16), "webinar", "creation", "198230", None, None, 12,
     "ai_infrastructure; observability", None, SE["lena"], "~40 attendees", None,
     "AI ops for industrial networks webinar", "3 follow-ups captured incl. refinery network team"),
    (13, D(2026, 6, 15), "customer_meeting", "stage_progress", "275890", "006UAE00111ALN", None, None,
     "iot_industrial; observability", "Orbit Integration", SE["lena"], "Grid Ops Manager", None,
     "First SFDC-tracked review of substation monitoring", "Pilot substations shortlisted"),
    (14, D(2026, 6, 12), "pov", "stage_progress", "287449", None, 5, None,
     "observability", None, SE["vikram"], "Student Services Lead", None,
     "Analytics PoV environment stood up", "Success criteria draft shared for sign-off"),
    (15, D(2026, 6, 11), "customer_meeting", "creation", "204551", None, 1, None,
     "security", "Al Dhafra Technologies", SE["rashid"], "Infra Manager", None,
     "ATM segmentation scoping conversation", "Workshop agreed — 8 Jul"),
    (16, D(2026, 6, 10), "internal_review", "learning", "356781", "006UAE00108AHK", None, None,
     "iot_industrial", "Orbit Integration", SE["vikram"], "AM, CX, partner SE", None,
     "Deal-risk review: crane connectivity TAC case", "Partner to run RF survey before next stage"),
    (17, D(2026, 6, 9), "demo", "stage_progress", "428117", "006UAE00112AMP", None, None,
     "collaboration", "BlueSummit Networks", SE["sara"], "Workplace Experience Team", None,
     "Collab suite demo for HQ tower", "Devices shortlist agreed"),
    (18, D(2026, 6, 5), "workshop", "creation", "428117", None, None, 5,
     "iot_industrial; observability", "Al Dhafra Technologies", SE["sara"], "Ops Director's team", None,
     "Smart building ops centre discovery", "Dashboard demo owed to ops director"),
    (19, D(2026, 6, 4), "customer_meeting", "stage_progress", "198230", "006UAE00104ADF", None, None,
     "data_center; iot_industrial", None, SE["lena"], "Refinery IT Lead", None,
     "Edge compute BoM and ruggedisation review", "BoM revision for hazardous-area racks"),
    (20, D(2026, 6, 2), "enablement_session", "learning", "275890", None, None, None,
     "observability", None, BE_LEAD["priya"], "SE team (country)", None,
     "Observability platform enablement for utilities patterns", "Two reusable dashboards published"),
    (21, D(2026, 5, 28), "customer_meeting", "stage_progress", "287449", "006UAE00116ART", None, None,
     "data_center", None, SE["vikram"], "Research Computing Lead", None,
     "Research DC fabric requirements gathering", "Bandwidth matrix received"),
    (22, D(2026, 5, 26), "demo", "creation", "150342", None, 4, None,
     "security; data_center", None, SE["rashid"], "Digital ID Programme Team", None,
     "Network layer concept demo for digital ID platform", "Awaiting RFP scope confirmation"),
    (23, D(2026, 5, 22), "workshop", "stage_progress", "198230", "006UAE00103ACD", None, None,
     "security; iot_industrial", "Orbit Integration", SE["lena"], "OT Security Team", None,
     "OT segmentation zoning workshop", "Zone model agreed; qualification advancing"),
    (24, D(2026, 5, 20), "site_visit", "stage_progress", "356781", None, 3, None,
     "iot_industrial; service_provider", "Orbit Integration", SE["vikram"], "Fleet Ops", None,
     "Depot visit for telemetry backhaul design", "Coverage map drafted; pricing review next"),
    (25, D(2026, 5, 15), "customer_meeting", "creation", "412006", None, None, 9,
     "enterprise_networking; service_provider", "BlueSummit Networks", SE["sara"],
     "Commercial Director", None,
     "NaaS commercial model exploration", "Partner pricing model session booked"),
    (26, D(2026, 5, 8), "event_followup", "creation", "198230", None, None, 12,
     "ai_infrastructure", None, SE["lena"], "Refinery network team", None,
     "Follow-up call from Future Energy Forum booth chat", "Qualified interest; idea logged"),
]
ACTIVITIES = [
    dict(activity_id=i, activity_date=d, activity_type=t, intent=intent, sav_id=sav,
         account_name=_acct(sav), deal_id=deal, internal_deal_id=internal, idea_id=idea,
         be_tags=tags, partner_names=partners, performed_by_email=by, participants=participants,
         asset_id=asset, summary=summary, outcome_next_step=outcome)
    for (i, d, t, intent, sav, deal, internal, idea, tags, partners, by, participants, asset, summary, outcome) in _A
]

# ---------------------------------------------------------------------------
# be_planning — one row per account x BE focus item
# ---------------------------------------------------------------------------
BE_PLANNING = [
    dict(plan_item_id=1, sav_id="204551", be_tag="security", priority="high",
         architecture_focus="Zero-trust + SOC modernization", milestone="SOC Phase 1 proposal accepted",
         milestone_due=D(2026, 7, 25), milestone_status="on_track",
         be_lead_email=BE_LEAD["youssef"], se_email=SE["rashid"],
         active_ask="BE SME for SOC sizing session", ask_owner_email=BE_LEAD["youssef"],
         ask_status="in_progress", last_review_date=D(2026, 6, 26), review_notes=None),
    dict(plan_item_id=2, sav_id="204551", be_tag="data_center", priority="medium",
         architecture_focus="DC East refresh alignment", milestone="BoM validated against roadmap",
         milestone_due=D(2026, 7, 10), milestone_status="at_risk",
         be_lead_email=BE_LEAD["priya"], se_email=SE["rashid"],
         active_ask="Validate switching BoM vs product roadmap", ask_owner_email=BE_LEAD["priya"],
         ask_status="open", last_review_date=D(2026, 6, 24),
         review_notes="Ask open 12 days past review -> overdue-ask rule demo"),
    dict(plan_item_id=3, sav_id="198230", be_tag="security", priority="high",
         architecture_focus="OT security zoning programme", milestone="Segmentation LLD approved",
         milestone_due=D(2026, 8, 15), milestone_status="on_track",
         be_lead_email=BE_LEAD["youssef"], se_email=SE["lena"],
         active_ask=None, ask_owner_email=None, ask_status=None,
         last_review_date=D(2026, 6, 30), review_notes=None),
    dict(plan_item_id=4, sav_id="198230", be_tag="iot_industrial", priority="medium",
         architecture_focus="Refinery edge + sensor estate", milestone="Edge compute pilot rack live",
         milestone_due=D(2026, 9, 30), milestone_status="planned",
         be_lead_email=None, se_email=SE["lena"], active_ask="IoT BE architect for hazardous-area design",
         ask_owner_email=SE["lena"], ask_status="open", last_review_date=D(2026, 7, 2),
         review_notes=None),
    dict(plan_item_id=5, sav_id="305112", be_tag="enterprise_networking", priority="high",
         architecture_focus="Campus Wi-Fi 7 + clinical-grade SLAs", milestone="Contract signed",
         milestone_due=D(2026, 7, 18), milestone_status="on_track",
         be_lead_email=BE_LEAD["khalifa"], se_email=SE["sara"],
         active_ask=None, ask_owner_email=None, ask_status=None,
         last_review_date=D(2026, 6, 27), review_notes=None),
    dict(plan_item_id=6, sav_id="287449", be_tag="enterprise_networking", priority="high",
         architecture_focus="Smart campus backbone", milestone="Proposal submitted",
         milestone_due=D(2026, 7, 15), milestone_status="on_track",
         be_lead_email=BE_LEAD["khalifa"], se_email=SE["vikram"],
         active_ask=None, ask_owner_email=None, ask_status=None,
         last_review_date=D(2026, 6, 28), review_notes=None),
    dict(plan_item_id=7, sav_id="287449", be_tag="observability", priority="medium",
         architecture_focus="Campus + research analytics", milestone="Analytics PoV kickoff",
         milestone_due=D(2026, 6, 20), milestone_status="missed",
         be_lead_email=None, se_email=SE["vikram"],
         active_ask="Success criteria sign-off from student services", ask_owner_email=SE["vikram"],
         ask_status="in_progress", last_review_date=D(2026, 6, 25),
         review_notes="Kickoff slipped 2 weeks; PoV env now live"),
    dict(plan_item_id=8, sav_id="150342", be_tag="security", priority="high",
         architecture_focus="Gov cloud security zone + zero trust", milestone="Architecture review passed",
         milestone_due=D(2026, 7, 20), milestone_status="on_track",
         be_lead_email=BE_LEAD["youssef"], se_email=SE["rashid"],
         active_ask="Reference architecture for sovereign cloud segmentation",
         ask_owner_email=BE_LEAD["youssef"], ask_status="in_progress",
         last_review_date=D(2026, 7, 1), review_notes=None),
    dict(plan_item_id=9, sav_id="356781", be_tag="iot_industrial", priority="medium",
         architecture_focus="Port + fleet telemetry", milestone="Crane connectivity issue resolved",
         milestone_due=D(2026, 7, 10), milestone_status="at_risk",
         be_lead_email=None, se_email=SE["vikram"],
         active_ask="RF survey results from partner", ask_owner_email=SE["vikram"],
         ask_status="in_progress", last_review_date=D(2026, 6, 29),
         review_notes="Linked to TAC 697190870"),
    dict(plan_item_id=10, sav_id="275890", be_tag="observability", priority="low",
         architecture_focus="Grid telemetry analytics", milestone="Pilot substation list agreed",
         milestone_due=D(2026, 8, 1), milestone_status="planned",
         be_lead_email=BE_LEAD["priya"], se_email=SE["lena"],
         active_ask=None, ask_owner_email=None, ask_status=None,
         last_review_date=D(2026, 6, 15), review_notes=None),
]
for _r in BE_PLANNING:
    _r["account_name"] = _acct(_r["sav_id"])

# ---------------------------------------------------------------------------
# be_reviews — Engine 1 account review cadence (v0.3)
# ---------------------------------------------------------------------------
BE_REVIEWS = [
    dict(review_id=1, review_date=D(2026, 6, 26), sav_id="204551",
         be_tags="security; data_center", be_lead_email=BE_LEAD["youssef"],
         se_email=SE["rashid"], am_email=AM["tariq"],
         inputs_from_be="SOC sizing template validated; DC BoM needs roadmap check",
         inputs_from_se_am="LOI expected after failover demo; SOC proposal in legal",
         decisions="Prioritise SOC Phase 1 close; BoM validation owned by data_center BE",
         follow_up_actions="Youssef to staff SOC sizing SME; Priya to validate switching BoM",
         next_review_date=D(2026, 7, 24)),
    dict(review_id=2, review_date=D(2026, 6, 30), sav_id="198230",
         be_tags="security; iot_industrial", be_lead_email=BE_LEAD["youssef"],
         se_email=SE["lena"], am_email=AM["nadia"],
         inputs_from_be="Segmentation LLD on track; hazardous-area edge design needs an architect",
         inputs_from_se_am="OT zoning agreed with customer; edge compute BoM in revision",
         decisions="Keep OT programme as the account anchor; raise IoT architect ask",
         follow_up_actions="Log IoT BE architect ask; revisit edge pilot rack date",
         next_review_date=D(2026, 7, 28)),
    dict(review_id=3, review_date=D(2026, 6, 27), sav_id="305112",
         be_tags="enterprise_networking", be_lead_email=BE_LEAD["khalifa"],
         se_email=SE["sara"], am_email=AM["james"],
         inputs_from_be="Clinical-grade Wi-Fi SLA design accepted by facilities",
         inputs_from_se_am="Contract signature targeted 14 Jul; IoT visibility demo well received",
         decisions="Hold weekly cadence until campus Wi-Fi contract signs",
         follow_up_actions=None,
         next_review_date=D(2026, 7, 25)),
    dict(review_id=4, review_date=D(2026, 6, 1), sav_id="287449",
         be_tags="enterprise_networking; observability", be_lead_email=BE_LEAD["khalifa"],
         se_email=SE["vikram"], am_email=AM["nadia"],
         inputs_from_be="Backbone design review complete; analytics PoV needs BE observers",
         inputs_from_se_am="Smart campus PoV wrapping; research DC fabric requirements arriving",
         decisions="Proposal submission end of June; analytics PoV to define success criteria",
         follow_up_actions="Vikram to chase success-criteria sign-off",
         next_review_date=D(2026, 6, 29)),  # PASSED on 2026-07-06 -> review-overdue rule demo
    dict(review_id=5, review_date=D(2026, 7, 1), sav_id="150342",
         be_tags="security; data_center", be_lead_email=BE_LEAD["youssef"],
         se_email=SE["rashid"], am_email=AM["nadia"],
         inputs_from_be="Sovereign-cloud reference architecture in progress",
         inputs_from_se_am="Proposal v2 requested with segmentation detail; RFP scope still unconfirmed",
         decisions="Architecture review pass is the gate for proposal v2",
         follow_up_actions="Youssef to deliver reference architecture before review",
         next_review_date=D(2026, 7, 29)),
    dict(review_id=6, review_date=D(2026, 6, 29), sav_id="356781",
         be_tags="iot_industrial", be_lead_email=BE_LEAD["priya"],
         se_email=SE["vikram"], am_email=AM["james"],
         inputs_from_be="Crane RF issue is a partner execution gap, not a product fault",
         inputs_from_se_am="Deal-risk review held; partner RF survey pending",
         decisions="Gate port IoT mesh stage progression on TAC 697190870 resolution",
         follow_up_actions="Track RF survey via partner gap; revisit at next review",
         next_review_date=D(2026, 7, 27)),
    dict(review_id=7, review_date=D(2026, 6, 15), sav_id="275890",
         be_tags="iot_industrial; observability", be_lead_email=BE_LEAD["priya"],
         se_email=SE["lena"], am_email=AM["james"],
         inputs_from_be="Grid telemetry analytics patterns ready for pilot",
         inputs_from_se_am="Substation monitoring now SFDC-tracked; pilot list being shortlisted",
         decisions="Pilot substation list to be agreed before August",
         follow_up_actions=None,
         next_review_date=D(2026, 7, 13)),
    dict(review_id=8, review_date=D(2026, 6, 22), sav_id="390215",
         be_tags="enterprise_networking", be_lead_email=BE_LEAD["khalifa"],
         se_email=SE["lena"], am_email=AM["tariq"],
         inputs_from_be="SD-WAN support-tier options prepared for negotiation",
         inputs_from_se_am="120-site rollout phasing agreed; licensing case still open",
         decisions="Close support-tier negotiation before rollout wave 1",
         follow_up_actions="Lena to chase licensing entitlement fix",
         next_review_date=D(2026, 7, 20)),
]
for _r in BE_REVIEWS:
    _r["account_name"] = _acct(_r["sav_id"])

# ---------------------------------------------------------------------------
# tac_cases — Engine 3 critical tracker
# ---------------------------------------------------------------------------
TAC_CASES = [
    dict(case_id="697201455", opened_date=D(2026, 6, 25), sav_id="204551",
         title="Core switch stack crash loop after upgrade", category="software_bug", severity="sev1",
         status="in_progress", owner_email=SE["rashid"],
         next_action="TAC to provide patched image ETA", next_action_owner_email=SE["rashid"],
         next_action_due=D(2026, 7, 2), partner_name="Al Dhafra Technologies",
         deal_id="006UAE00101AAK", last_update_date=D(2026, 6, 30), escalated=False,
         escalation_path=None,
         notes="THE demo case: sev1, 6 days silent on 2026-07-06 -> breaches 2d SLA, deal at risk"),
    dict(case_id="697198322", opened_date=D(2026, 6, 18), sav_id="305112",
         title="Wireless controller HA failover flapping", category="configuration", severity="sev2",
         status="pending_cisco", owner_email=SE["sara"],
         next_action="Review HA config with BU escalation team", next_action_owner_email=SE["sara"],
         next_action_due=D(2026, 7, 1), partner_name="BlueSummit Networks",
         deal_id="006UAE00105AEG", last_update_date=D(2026, 6, 29), escalated=False,
         escalation_path=None, notes="7 days silent -> breaches sev2 3d SLA"),
    dict(case_id="697190870", opened_date=D(2026, 6, 10), sav_id="356781",
         title="IoT gateway packet loss at port cranes", category="performance", severity="sev2",
         status="pending_partner", owner_email=SE["vikram"],
         next_action="Partner to run RF survey at crane row 3", next_action_owner_email=SE["vikram"],
         next_action_due=D(2026, 7, 9), partner_name="Orbit Integration",
         deal_id="006UAE00108AHK", last_update_date=D(2026, 7, 4), escalated=False,
         escalation_path=None, notes="Partner-parameter row -> Engine 2 feedback loop"),
    dict(case_id="697185540", opened_date=D(2026, 5, 28), sav_id="150342",
         title="Firewall HA sync failure on policy push", category="software_bug", severity="sev3",
         status="escalated", owner_email=SE["rashid"],
         next_action="BU escalation review call", next_action_owner_email=SE["rashid"],
         next_action_due=D(2026, 7, 4), partner_name=None, deal_id=None,
         last_update_date=D(2026, 7, 2), escalated=True,
         escalation_path="HTTS + BU duty manager", notes=None),
    dict(case_id="697182219", opened_date=D(2026, 5, 20), sav_id="390215",
         title="SD-WAN licensing portal entitlement mismatch", category="licensing", severity="sev4",
         status="pending_cisco", owner_email=SE["lena"],
         next_action="Licensing team ticket attached; await sync fix", next_action_owner_email=SE["lena"],
         next_action_due=D(2026, 7, 10), partner_name="NexusWave IT", deal_id=None,
         last_update_date=D(2026, 6, 27), escalated=False, escalation_path=None, notes=None),
    dict(case_id="697176003", opened_date=D(2026, 5, 12), sav_id="275890",
         title="Substation router memory leak", category="software_bug", severity="sev3",
         status="in_progress", owner_email=SE["lena"],
         next_action="Confirm fix included in 17.9.5 release", next_action_owner_email=SE["lena"],
         next_action_due=D(2026, 7, 8), partner_name="Orbit Integration", deal_id=None,
         last_update_date=D(2026, 7, 1), escalated=False, escalation_path=None, notes=None),
    dict(case_id="697170112", opened_date=D(2026, 4, 30), sav_id="287449",
         title="802.1X auth storms on exam days", category="configuration", severity="sev3",
         status="resolved", owner_email=SE["vikram"],
         next_action="Document as prevention pattern", next_action_owner_email=SE["vikram"],
         next_action_due=D(2026, 6, 20), partner_name=None, deal_id=None,
         last_update_date=D(2026, 6, 18), escalated=False, escalation_path=None,
         notes="Pattern #2 documented from this case"),
    dict(case_id="697165980", opened_date=D(2026, 4, 22), sav_id="198230",
         title="OT sensor VLAN drops after vendor firmware push", category="interoperability",
         severity="sev2", status="resolved", owner_email=SE["lena"],
         next_action="Confirm two clean weeks then close", next_action_owner_email=SE["lena"],
         next_action_due=D(2026, 5, 30), partner_name="Orbit Integration", deal_id=None,
         last_update_date=D(2026, 5, 28), escalated=False, escalation_path=None, notes=None),
    dict(case_id="697160424", opened_date=D(2026, 4, 10), sav_id="412006",
         title="Guest portal certificate expiry outage", category="configuration", severity="sev2",
         status="closed", owner_email=SE["sara"],
         next_action="Closed — prevention pattern documented", next_action_owner_email=None,
         next_action_due=D(2026, 5, 1), partner_name="BlueSummit Networks", deal_id=None,
         last_update_date=D(2026, 4, 28), escalated=False, escalation_path=None, notes=None),
    dict(case_id="697203817", opened_date=D(2026, 7, 1), sav_id="428117",
         title="Collab endpoints failing registration on floors 12-14", category="configuration",
         severity="sev3", status="open", owner_email=SE["sara"],
         next_action="Collect endpoint logs from 3 floors", next_action_owner_email=SE["sara"],
         next_action_due=D(2026, 7, 5), partner_name="BlueSummit Networks",
         deal_id="006UAE00112AMP", last_update_date=D(2026, 7, 2), escalated=False,
         escalation_path=None, notes=None),
    # ── Daily Brief demo cases (2026-07-20), both owned by the demo SE. ─────
    # 7001111: raised to sev1 ~12h before generation, Cisco Pending ~10h —
    # the hour-scale columns are stamped at generation time (T helper), so
    # "prepare for the demo" makes them fresh again on every reset.
    dict(case_id="7001111", opened_date=D(2026, 7, 3), sav_id="612001",
         title="ISE nodes getting out of sync", category="software_bug",
         severity="sev1", status="pending_cisco", owner_email=SE["ghajjar"],
         next_action="TAC engineering to deliver node-sync root cause and recovery plan",
         next_action_owner_email=SE["ghajjar"], next_action_due=D(2026, 7, 7),
         partner_name=None, deal_id=None, last_update_date=D(2026, 7, 6),
         escalated=False, escalation_path=None,
         notes="Raised sev2 -> sev1; production authentication impact at Bank Alpha",
         cc_emails=None, severity_since=T(12), status_since=T(10)),
    # 7009877: opened 104 days before the anchor -> ">90 days open" stays true
    # on every regeneration; linked deal 34234 carries the risk flag.
    dict(case_id="7009877", opened_date=D(2026, 3, 24), sav_id="618377",
         title="Wireless disconnections across branch stores", category="performance",
         severity="sev3", status="in_progress", owner_email=SE["ghajjar"],
         next_action="Collect controller logs after RF profile change",
         next_action_owner_email=SE["ghajjar"], next_action_due=D(2026, 7, 10),
         partner_name=None, deal_id="34234", last_update_date=D(2026, 7, 2),
         escalated=False, escalation_path=None,
         notes="Customer complaining; open >90 days; deal 34234 (LAN Modernization, $1M) at risk",
         cc_emails=None, severity_since=None, status_since=None),
]
for _r in TAC_CASES:
    _r["account_name"] = _acct(_r["sav_id"])

# ---------------------------------------------------------------------------
# cx_engagements — Engine 3 governance
# ---------------------------------------------------------------------------
CX_ENGAGEMENTS = [
    dict(engagement_id=1, sav_id="204551", engagement_name="Branch Wave 2 deployment",
         engagement_type="delivery", status="in_delivery", intake_checklist_complete=True,
         ready_for_delivery=True, owner_cx_email=CX["dana"], owner_se_email=SE["rashid"],
         owner_am_email=AM["tariq"], blockers=None,
         next_action="Wave 3 cutover plan review", next_action_due=D(2026, 7, 11),
         start_date=D(2026, 4, 15), target_end_date=D(2026, 9, 30),
         last_update_date=D(2026, 7, 1), notes=None),
    dict(engagement_id=2, sav_id="412006", engagement_name="Guest Wi-Fi adoption program",
         engagement_type="adoption", status="blocked", intake_checklist_complete=True,
         ready_for_delivery=True, owner_cx_email=CX["dana"], owner_se_email=SE["sara"],
         owner_am_email=AM["tariq"],
         blockers="Customer IT lead on extended leave; access approvals frozen",
         next_action="Escalate access approvals to hotel GM", next_action_due=D(2026, 6, 30),
         start_date=D(2026, 5, 10), target_end_date=D(2026, 8, 31),
         last_update_date=D(2026, 6, 24),
         notes="12 days silent on 2026-07-06 -> breaches 7d CX SLA (demo row)"),
    dict(engagement_id=3, sav_id="287449", engagement_name="Smart campus design workshop",
         engagement_type="expert_services", status="intake_review", intake_checklist_complete=False,
         ready_for_delivery=False, owner_cx_email=CX["dana"], owner_se_email=SE["vikram"],
         owner_am_email=AM["nadia"], blockers=None,
         next_action="Complete intake checklist with CX PM", next_action_due=D(2026, 7, 7),
         start_date=None, target_end_date=None, last_update_date=D(2026, 7, 2), notes=None),
    dict(engagement_id=4, sav_id="198230", engagement_name="OT segmentation delivery readiness",
         engagement_type="delivery", status="accepted", intake_checklist_complete=True,
         ready_for_delivery=False, owner_cx_email=CX["dana"], owner_se_email=SE["lena"],
         owner_am_email=AM["nadia"], blockers=None,
         next_action="Handover gate: finalize LLD sign-off", next_action_due=D(2026, 7, 9),
         start_date=D(2026, 8, 1), target_end_date=D(2026, 12, 15),
         last_update_date=D(2026, 6, 30),
         notes="Ready-for-delivery gate demo: accepted but gate not yet passed"),
    dict(engagement_id=5, sav_id="390215", engagement_name="SD-WAN adoption review",
         engagement_type="adoption", status="completed", intake_checklist_complete=True,
         ready_for_delivery=True, owner_cx_email=CX["dana"], owner_se_email=SE["lena"],
         owner_am_email=AM["tariq"], blockers=None,
         next_action="Share adoption scorecard with account team", next_action_due=D(2026, 6, 20),
         start_date=D(2026, 3, 1), target_end_date=D(2026, 6, 15),
         last_update_date=D(2026, 6, 15), notes=None),
    dict(engagement_id=6, sav_id="275890", engagement_name="Renewal risk assessment",
         engagement_type="renewal_risk", status="proposed", intake_checklist_complete=False,
         ready_for_delivery=False, owner_cx_email=CX["dana"], owner_se_email=SE["lena"],
         owner_am_email=AM["james"], blockers=None,
         next_action="Scope call with CX renewals team", next_action_due=D(2026, 7, 8),
         start_date=None, target_end_date=None, last_update_date=D(2026, 7, 2), notes=None),
]
for _r in CX_ENGAGEMENTS:
    _r["account_name"] = _acct(_r["sav_id"])

# ---------------------------------------------------------------------------
# prevention_patterns — Engine 3 "detect early / prevent" notes
# ---------------------------------------------------------------------------
PREVENTION_PATTERNS = [
    dict(pattern_id=1, title="Certificate expiry on guest portals",
         symptom="Guest Wi-Fi portal outage; users see TLS errors",
         early_signal="Any portal certificate <45 days from expiry without a renewal ticket",
         prevention_note="Quarterly certificate inventory; auto-reminder 60 days before expiry",
         category="configuration", be_tags="enterprise_networking",
         related_case_ids="697160424", author_email=SE["sara"], added_date=D(2026, 5, 2)),
    dict(pattern_id=2, title="Auth storms on high-density days",
         symptom="RADIUS overload and mass re-authentication during exams/events",
         early_signal="Auth rate 3x baseline within the first hour of a scheduled event",
         prevention_note="Enable auth rate limiting; staged exam-day SSID profile pre-tested each term",
         category="configuration", be_tags="enterprise_networking",
         related_case_ids="697170112", author_email=SE["vikram"], added_date=D(2026, 6, 20)),
    dict(pattern_id=3, title="Stack upgrade image mismatch",
         symptom="Switch stack crash loop immediately after software upgrade",
         early_signal="Mixed image versions reported in the pre-upgrade check",
         prevention_note="Mandatory pre-upgrade image audit script; never skip the ISSU pre-check",
         category="software_bug", be_tags="enterprise_networking; data_center",
         related_case_ids="697201455", author_email=SE["rashid"], added_date=D(2026, 7, 1)),
    dict(pattern_id=4, title="OT VLAN drops after vendor firmware pushes",
         symptom="Sensor VLANs drop following third-party vendor firmware updates",
         early_signal="Vendor maintenance notices absent from the joint change calendar",
         prevention_note="Joint change calendar with the OT vendor; pre/post connectivity probe on every push",
         category="interoperability", be_tags="iot_industrial",
         related_case_ids="697165980", author_email=SE["lena"], added_date=D(2026, 6, 1)),
    dict(pattern_id=5, title="Smart licensing sync drift",
         symptom="Entitlement mismatch blocks feature activation mid-deployment",
         early_signal="Smart-account sync warnings appearing in platform logs",
         prevention_note="Monthly smart-account sync check added to the ops runbook",
         category="licensing", be_tags="enterprise_networking",
         related_case_ids="697182219", author_email=SE["lena"], added_date=D(2026, 6, 10)),
]

# ---------------------------------------------------------------------------
# handoffs — Engine 3 the handoff record itself (v0.3)
# ---------------------------------------------------------------------------
HANDOFFS = [
    dict(handoff_id=1, requested_date=D(2026, 6, 29), sav_id="198230",
         deal_id="006UAE00103ACD", engagement_id=4, handoff_type="presales_to_delivery",
         from_owner_email=SE["lena"], to_owner_email=CX["dana"],
         criteria_summary="LLD signed off; BoM validated; support plan agreed; zone model documented",
         criteria_met=False, status="requested", decided_date=None, rejection_reason=None,
         notes="Demo row: requested 7 days ago on 2026-07-06 -> breaches 5d pending SLA"),
    dict(handoff_id=2, requested_date=D(2026, 4, 10), sav_id="204551",
         deal_id="006UAE00114APR", engagement_id=1, handoff_type="presales_to_delivery",
         from_owner_email=SE["rashid"], to_owner_email=CX["dana"],
         criteria_summary="Wave plan approved; site survey pack complete; rollback procedure tested",
         criteria_met=True, status="accepted", decided_date=D(2026, 4, 14),
         rejection_reason=None, notes="Branch Wave 2 delivery started on time"),
    dict(handoff_id=3, requested_date=D(2026, 3, 2), sav_id="390215",
         deal_id="006UAE00109AJL", engagement_id=5, handoff_type="delivery_to_cx",
         from_owner_email=SE["lena"], to_owner_email=CX["dana"],
         criteria_summary="Pilot sites live; adoption baseline captured; runbook handed over",
         criteria_met=True, status="accepted", decided_date=D(2026, 3, 5),
         rejection_reason=None, notes=None),
    dict(handoff_id=4, requested_date=D(2026, 5, 8), sav_id="412006",
         deal_id=None, engagement_id=2, handoff_type="presales_to_delivery",
         from_owner_email=SE["sara"], to_owner_email=CX["dana"],
         criteria_summary="Guest portal config baselined; access approvals in place",
         criteria_met=False, status="rejected", decided_date=D(2026, 5, 12),
         rejection_reason="Intake checklist incomplete — customer access approvals missing",
         notes="Rejected handoffs post to the governance space"),
    dict(handoff_id=5, requested_date=D(2026, 5, 20), sav_id="412006",
         deal_id=None, engagement_id=2, handoff_type="presales_to_delivery",
         from_owner_email=SE["sara"], to_owner_email=CX["dana"],
         criteria_summary="Guest portal config baselined; access approvals in place (resubmission)",
         criteria_met=True, status="accepted", decided_date=D(2026, 5, 26),
         rejection_reason=None, notes="Resubmission of handoff 4 after checklist completion"),
    dict(handoff_id=6, requested_date=D(2026, 7, 2), sav_id="275890",
         deal_id=None, engagement_id=6, handoff_type="cx_to_renewal",
         from_owner_email=CX["dana"], to_owner_email=AM["james"],
         criteria_summary="Renewal risk scored; adoption gaps documented; exec sponsor named",
         criteria_met=True, status="in_review", decided_date=None, rejection_reason=None,
         notes=None),
    dict(handoff_id=7, requested_date=D(2026, 7, 3), sav_id="305112",
         deal_id="006UAE00105AEG", engagement_id=None, handoff_type="presales_to_delivery",
         from_owner_email=SE["sara"], to_owner_email=CX["dana"],
         criteria_summary="Contract signature pending; staging plan drafted; clinical SLA matrix agreed",
         criteria_met=False, status="in_review", decided_date=None, rejection_reason=None,
         notes="Early gate check ahead of 14 Jul signature"),
    dict(handoff_id=8, requested_date=D(2026, 6, 18), sav_id="287449",
         deal_id=None, engagement_id=3, handoff_type="partner_to_cisco",
         from_owner_email=SE["vikram"], to_owner_email=CX["dana"],
         criteria_summary="Workshop scope agreed; partner design artifacts transferred",
         criteria_met=False, status="rework", decided_date=D(2026, 6, 24),
         rejection_reason=None,
         notes="Partner design artifacts incomplete — returned for rework with a checklist"),
]
for _r in HANDOFFS:
    _r["account_name"] = _acct(_r["sav_id"])

# ---------------------------------------------------------------------------
# SFDC raw export (import-map demo): the funnel rows in RAW report form,
# plus 2 NEW deals, 1 stage change, and 2 dirty rows for the quarantine demo.
# ---------------------------------------------------------------------------
_RAW_STAGE = {
    "1_prospect": "1 - Prospect", "2_qualification": "2 - Qualification",
    "3_proposal": "3 - Proposal", "4_negotiation": "4 - Negotiation",
    "5_closed_won": "5 - Closed Won", "6_closed_lost": "6 - Closed Lost",
}
_RAW_FORECAST = {"pipeline": "Pipeline", "upside": "Best Case", "commit": "Commit", "closed": "Closed"}
_RAW_QUARTER = {"FY26Q3": "FY2026 Q3", "FY26Q4": "FY2026 Q4", "FY27Q1": "FY2027 Q1", "FY27Q2": "FY2027 Q2"}
_RAW_TAG = {
    "security": "Security", "enterprise_networking": "Enterprise Networking",
    "data_center": "Data Center", "collaboration": "Collaboration",
    "service_provider": "Service Provider", "observability": "Observability",
    "iot_industrial": "Internet of Things", "ai_infrastructure": "AI Infrastructure",
}

def _raw_tags(slugs):
    if not slugs:
        return None
    return "; ".join(_RAW_TAG[s.strip()] for s in slugs.split(";"))

def sfdc_export_rows():
    rows = []
    for r in FUNNEL:
        raw = {
            "Opportunity ID": r["deal_id"],
            "Opportunity Name": r["opportunity_name"],
            "Account Name": r["account_name"],
            "SAV ID": r["sav_id"],
            "Stage": _RAW_STAGE[r["stage"]],
            "Forecast Category": _RAW_FORECAST[r["forecast_category"]],
            "Amount (converted)": r["amount_usd"],
            "Close Date": r["close_date"],
            "Fiscal Period": _RAW_QUARTER[r["fiscal_quarter"]],
            "Opportunity Owner": r["am_email"],
            "Pre-Sales Engineer": r["se_email"],
            "Technology Group": _raw_tags(r["be_tags"]),
            "Partner Account": r["partner_names"],
        }
        rows.append(raw)
    # Delta 1: stage change on an existing deal (Medical IoT Visibility 2 -> 3)
    for raw in rows:
        if raw["Opportunity ID"] == "006UAE00119AUV":
            raw["Stage"] = "3 - Proposal"
            raw["Forecast Category"] = "Best Case"
    # Delta 2: two NEW deals not in the workbook yet
    rows.append({
        "Opportunity ID": "006UAE00121AWX", "Opportunity Name": "Smart City Sensor Backbone",
        "Account Name": _acct("150342"), "SAV ID": "150342", "Stage": "1 - Prospect",
        "Forecast Category": "Pipeline", "Amount (converted)": 850000,
        "Close Date": D(2026, 11, 15), "Fiscal Period": "FY2027 Q1",
        "Opportunity Owner": AM["nadia"], "Pre-Sales Engineer": SE["rashid"],
        "Technology Group": "Internet of Things; Enterprise Networking", "Partner Account": None})
    rows.append({
        "Opportunity ID": "006UAE00122AXY", "Opportunity Name": "Fraud Analytics Infrastructure",
        "Account Name": _acct("204551"), "SAV ID": "204551", "Stage": "2 - Qualification",
        "Forecast Category": "Best Case", "Amount (converted)": 610000,
        "Close Date": D(2026, 10, 10), "Fiscal Period": "FY2027 Q1",
        "Opportunity Owner": AM["tariq"], "Pre-Sales Engineer": SE["rashid"],
        "Technology Group": "Data Center; Security", "Partner Account": "Al Dhafra Technologies"})
    # Dirty rows: quarantine demo (bad SAV ID pattern; unknown stage value)
    rows.append({
        "Opportunity ID": "006UAE00123AYZ", "Opportunity Name": "Head Office UPS Network",
        "Account Name": "Sandstone Properties", "SAV ID": "TBD", "Stage": "2 - Qualification",
        "Forecast Category": "Pipeline", "Amount (converted)": 120000,
        "Close Date": D(2026, 9, 5), "Fiscal Period": "FY2027 Q1",
        "Opportunity Owner": AM["tariq"], "Pre-Sales Engineer": SE["sara"],
        "Technology Group": "Enterprise Networking", "Partner Account": None})
    rows.append({
        "Opportunity ID": "006UAE00124AZA", "Opportunity Name": "Legacy WAN Decommission",
        "Account Name": _acct("390215"), "SAV ID": "390215", "Stage": "7 - On Hold",
        "Forecast Category": "Pipeline", "Amount (converted)": 90000,
        "Close Date": D(2026, 12, 1), "Fiscal Period": "FY2027 Q2",
        "Opportunity Owner": AM["tariq"], "Pre-Sales Engineer": SE["lena"],
        "Technology Group": "Enterprise Networking", "Partner Account": None})
    return rows

# ═══════════════════════════════════════════════════════════════════════════
# Engines 2 / 4 / 5 / 6 / 7 / 10 — the connective-tissue tenants.
# Every row below exists to make a cell of the shared-key matrix TRUE:
#   partners.partner_name  == the names used in funnel/tac (1↔2, 3↔2 bridge)
#   AST-101 / AST-102      == the asset ids activities already reference (1↔4)
#   EVT-101 capture        →  idea 12 (the event-to-pipeline chain, 5↔1)
#   partner_feedback       →  TAC 697190870 (the 3→2 loop)
#   members                →  partners (10↔2), influence → ideas/deals (10↔1)
# ═══════════════════════════════════════════════════════════════════════════

PARTNERS = [
    dict(partner_id="PTR-101", partner_name="Al Dhafra Technologies", tier="gold",
         focus_be_tags="enterprise_networking; data_center", coverage_verticals="banking_finance; education; real_estate_construction",
         pam_email=AM["tariq"], active=True, notes=None),
    dict(partner_id="PTR-102", partner_name="NexusWave IT", tier="gold",
         focus_be_tags="security", coverage_verticals="banking_finance; energy_oil_gas; retail",
         pam_email=AM["nadia"], active=True, notes=None),
    dict(partner_id="PTR-103", partner_name="BlueSummit Networks", tier="silver",
         focus_be_tags="enterprise_networking; collaboration", coverage_verticals="healthcare; hospitality; real_estate_construction",
         pam_email=AM["tariq"], active=True, notes=None),
    dict(partner_id="PTR-104", partner_name="Orbit Integration", tier="silver",
         focus_be_tags="iot_industrial; observability", coverage_verticals="energy_oil_gas; transport_logistics; utilities",
         pam_email=AM["james"], active=True, notes="Strong OT bench; delivery quality under watch (crane case)"),
    # Daily Brief demo (2026-07-20): the suggestion target for deal 321432 —
    # three POSITIVE Multicloud Defense implementation feedbacks on record.
    dict(partner_id="PTR-105", partner_name="PartnerX", tier="gold",
         focus_be_tags="security", coverage_verticals="banking_finance; telco_service_provider; retail",
         pam_email=AM["tariq"], active=True,
         notes="Multicloud Defense specialist practice; three positive implementation feedbacks on record"),
]

PARTNER_MOTIONS = [
    dict(motion_id=1, motion_date=D(2026, 3, 10), partner_id="PTR-102",
         motion_type="enablement_session", sav_id="198230", account_name=_acct("198230"),
         deal_id="006UAE00118ATU", idea_id=1, asset_id=None, se_sponsor_email=SE["lena"],
         outcome="win", notes="Cyber-range enablement that carried the FY26Q3 win"),
    dict(motion_id=2, motion_date=D(2026, 6, 5), partner_id="PTR-104",
         motion_type="joint_pov", sav_id="356781", account_name=_acct("356781"),
         deal_id="006UAE00108AHK", idea_id=None, asset_id=None, se_sponsor_email=SE["vikram"],
         outcome="none_yet", notes="Port IoT mesh PoV; blocked on crane RF issue"),
    dict(motion_id=3, motion_date=D(2026, 6, 18), partner_id="PTR-101",
         motion_type="joint_workshop", sav_id="204551", account_name=_acct("204551"),
         deal_id="006UAE00101AAK", idea_id=None, asset_id="AST-101", se_sponsor_email=SE["rashid"],
         outcome="proposal", notes="DC East failover workshop using the demo kit"),
    dict(motion_id=4, motion_date=D(2026, 6, 25), partner_id="PTR-103",
         motion_type="shadow_demo", sav_id="412006", account_name=_acct("412006"),
         deal_id=None, idea_id=9, asset_id=None, se_sponsor_email=SE["sara"],
         outcome="creation", notes="NaaS pitch shadowing; fed the venue-NaaS idea"),
]

PARTNER_FEEDBACK = [
    dict(feedback_id=1, received_date=D(2026, 6, 28), partner_id="PTR-104",
         source="tac", category="delivery_quality", severity="high",
         summary="Crane-row RF design misjudged; packet loss traced to AP placement",
         related_case_id="697190870", decided_action="enablement_fix", status="in_progress",
         owner_email=SE["vikram"]),
    dict(feedback_id=2, received_date=D(2026, 6, 20), partner_id="PTR-103",
         source="cx", category="responsiveness", severity="medium",
         summary="Slow turnaround on guest-Wi-Fi adoption actions during IT lead absence",
         related_case_id=None, decided_action="guardrail", status="open",
         owner_email=SE["sara"]),
    dict(feedback_id=3, received_date=D(2026, 5, 15), partner_id="PTR-102",
         source="customer", category="skills_gap", severity="low",
         summary="Customer asked for deeper SOC automation scripting depth",
         related_case_id=None, decided_action="enablement_fix", status="done",
         owner_email=SE["rashid"]),
    # Daily Brief demo (2026-07-20): PartnerX's three POSITIVE Multicloud
    # Defense implementation feedbacks — the basis of the bot's suggestion.
    dict(feedback_id=4, received_date=D(2026, 5, 10), partner_id="PTR-105",
         source="customer", category="positive", severity="low",
         summary="Multicloud Defense implementation at a regional bank delivered ahead of schedule; clean policy migration",
         related_case_id=None, decided_action="none_yet", status="done",
         owner_email=SE["rashid"]),
    dict(feedback_id=5, received_date=D(2026, 6, 2), partner_id="PTR-105",
         source="account_team", category="positive", severity="low",
         summary="Second Multicloud Defense implementation praised — complex egress policy set automated end to end",
         related_case_id=None, decided_action="none_yet", status="done",
         owner_email=SE["ghajjar"]),
    dict(feedback_id=6, received_date=D(2026, 6, 25), partner_id="PTR-105",
         source="cx", category="positive", severity="low",
         summary="CSAT 5/5 on Multicloud Defense implementation and handover runbooks",
         related_case_id=None, decided_action="none_yet", status="done",
         owner_email=SE["ghajjar"]),
]

# partner_gaps — Engine 2's first-class gap ledger with a closure lifecycle (v0.3).
# Gap 1 is the golden-thread row: TAC 697190870 -> feedback 1 -> gap -> session 2.
PARTNER_GAPS = [
    dict(gap_id=1, identified_date=D(2026, 6, 29), partner_id="PTR-104",
         gap_type="execution_quality", be_tags="iot_industrial", severity="high",
         source="tac", description="RF design capability gap exposed at port crane rows",
         closure_action="enablement_fix", linked_feedback_id=1, linked_session_id=2,
         status="in_progress", target_close_date=D(2026, 7, 31), closed_date=None,
         owner_email=SE["vikram"]),
    dict(gap_id=2, identified_date=D(2026, 5, 16), partner_id="PTR-102",
         gap_type="technical_skills", be_tags="security", severity="medium",
         source="customer", description="SOC automation scripting depth below customer expectation",
         closure_action="enablement_fix", linked_feedback_id=3, linked_session_id=None,
         status="closed", target_close_date=D(2026, 6, 30), closed_date=D(2026, 6, 25),
         owner_email=SE["rashid"]),
    dict(gap_id=3, identified_date=D(2026, 5, 20), partner_id="PTR-103",
         gap_type="responsiveness", be_tags=None, severity="high",
         source="cx", description="Slow turnaround on adoption actions during customer IT lead absence",
         closure_action="guardrail", linked_feedback_id=2, linked_session_id=None,
         status="open", target_close_date=D(2026, 6, 30), closed_date=None,
         owner_email=SE["sara"]),  # OPEN past target_close -> gap-overdue rule demo
    dict(gap_id=4, identified_date=D(2026, 4, 22), partner_id="PTR-101",
         gap_type="coverage", be_tags="data_center", severity="medium",
         source="account_team", description="No certified DC specialist based in Abu Dhabi region",
         closure_action="enablement_fix", linked_feedback_id=None, linked_session_id=None,
         status="in_progress", target_close_date=D(2026, 8, 15), closed_date=None,
         owner_email=SE["rashid"]),
    dict(gap_id=5, identified_date=D(2026, 4, 30), partner_id="PTR-102",
         gap_type="coverage", be_tags=None, severity="low",
         source="partner_self", description="Limited after-hours support coverage for retail rollouts",
         closure_action="guardrail", linked_feedback_id=None, linked_session_id=None,
         status="accepted_risk", target_close_date=None, closed_date=None,
         owner_email=SE["lena"]),
    dict(gap_id=6, identified_date=D(2026, 6, 3), partner_id="PTR-104",
         gap_type="technical_skills", be_tags="observability", severity="medium",
         source="cx", description="Telemetry pipeline tuning skills missing for utilities pilots",
         closure_action="enablement_fix", linked_feedback_id=None, linked_session_id=None,
         status="open", target_close_date=D(2026, 8, 10), closed_date=None,
         owner_email=SE["lena"]),
    dict(gap_id=7, identified_date=D(2026, 6, 12), partner_id="PTR-103",
         gap_type="execution_quality", be_tags="collaboration", severity="medium",
         source="account_team", description="Device staging errors during HQ tower collab pilot",
         closure_action="guardrail", linked_feedback_id=None, linked_session_id=None,
         status="in_progress", target_close_date=D(2026, 7, 25), closed_date=None,
         owner_email=SE["sara"]),
    dict(gap_id=8, identified_date=D(2026, 5, 5), partner_id="PTR-101",
         gap_type="responsiveness", be_tags=None, severity="low",
         source="account_team", description="Quote turnaround exceeding 5 days on education deals",
         closure_action="pursuit_adjustment", linked_feedback_id=None, linked_session_id=None,
         status="closed", target_close_date=D(2026, 6, 15), closed_date=D(2026, 6, 10),
         owner_email=SE["vikram"]),
    dict(gap_id=9, identified_date=D(2026, 6, 20), partner_id="PTR-102",
         gap_type="technical_skills", be_tags="ai_infrastructure", severity="high",
         source="account_team", description="No AI infrastructure sizing capability for upcoming pursuits",
         closure_action="enablement_fix", linked_feedback_id=None, linked_session_id=5,
         status="open", target_close_date=D(2026, 9, 1), closed_date=None,
         owner_email=SE["rashid"]),
    dict(gap_id=10, identified_date=D(2026, 6, 24), partner_id="PTR-104",
         gap_type="execution_quality", be_tags="iot_industrial", severity="medium",
         source="customer", description="Documentation quality inconsistent on OT handover packs",
         closure_action="guardrail", linked_feedback_id=None, linked_session_id=None,
         status="in_progress", target_close_date=D(2026, 8, 5), closed_date=None,
         owner_email=SE["vikram"]),
    # Daily Brief demo (2026-07-20): the "partner gap in technology" that puts
    # deal 321432 (Multicloud Defense) at risk — Orbit is the deal's partner.
    dict(gap_id=11, identified_date=D(2026, 6, 20), partner_id="PTR-104",
         gap_type="technical_skills", be_tags="security", severity="high",
         source="account_team",
         description="No Multicloud Defense implementation capability — flagged on deal 321432 (Al Noor Technologies)",
         closure_action="pursuit_adjustment", linked_feedback_id=None, linked_session_id=None,
         status="open", target_close_date=D(2026, 8, 30), closed_date=None,
         owner_email=SE["ghajjar"]),
]

# Links (2026-07-20) so "send me the details" renders clickable URLs in Webex
# markdown. The documents are fictional; the site comes from SHAREPOINT_SITE_URL.
_SITE = (os.getenv("SHAREPOINT_SITE_URL") or "https://sharepoint.invalid/sites/demo").strip().rstrip("/")
_SP = f"{_SITE}/Shared%20Documents"

ASSETS = [
    dict(asset_id="AST-101", title="Dual-DC failover demo kit", asset_type="demo",
         be_tags="enterprise_networking; data_center", verticals="banking_finance; government",
         version="2.1", owner_email=SE["rashid"], readiness="ready",
         location_url=f"{_SP}/Assets/Dual-DC-Failover-Demo-Kit", added_date=D(2026, 4, 2)),
    dict(asset_id="AST-102", title="Smart campus PoV blueprint", asset_type="runbook",
         be_tags="enterprise_networking; observability", verticals="education",
         version="1.3", owner_email=SE["vikram"], readiness="ready",
         location_url=f"{_SP}/Assets/Smart-Campus-PoV-Blueprint", added_date=D(2026, 5, 6)),
    dict(asset_id="AST-103", title="SD-WAN bake-off competitive card", asset_type="competitive_card",
         be_tags="enterprise_networking", verticals="retail",
         version="0.9", owner_email=SE["lena"], readiness="needs_refresh",
         location_url=f"{_SP}/Assets/SDWAN-Bakeoff-Competitive-Card", added_date=D(2026, 3, 20)),
    dict(asset_id="AST-104", title="OT segmentation reference design", asset_type="reference_design",
         be_tags="security; iot_industrial", verticals="energy_oil_gas; utilities",
         version="1.0", owner_email=SE["lena"], readiness="ready",
         location_url=f"{_SP}/Assets/OT-Segmentation-Reference-Design", added_date=D(2026, 5, 28)),
    # Daily Brief demo (2026-07-20): the "one new demo added and ready" —
    # added 1 day before the anchor so it lands in the while-you-were-gone
    # window; topical match for the Microsegmentation capture (turn 3).
    dict(asset_id="AST-105", title="Container Microsegmentation Demo", asset_type="demo",
         be_tags="security", verticals="banking_finance; telco_service_provider",
         version="1.0", owner_email=SE["ghajjar"], readiness="ready",
         location_url=f"{_SP}/Demos/Container-Microsegmentation-Demo", added_date=D(2026, 7, 5)),
]

ASSET_USAGE = [
    dict(usage_id=1, used_date=D(2026, 7, 2), asset_id="AST-101", used_by_email=SE["rashid"],
         sav_id="204551", account_name=_acct("204551"), deal_id="006UAE00101AAK",
         idea_id=None, activity_id=1, outcome_note="Failover demo sealed the LOI ask"),
    dict(usage_id=2, used_date=D(2026, 6, 28), asset_id="AST-102", used_by_email=SE["vikram"],
         sav_id="287449", account_name=_acct("287449"), deal_id="006UAE00107AGJ",
         idea_id=None, activity_id=4, outcome_note="PoV wrap-up readout"),
    dict(usage_id=3, used_date=D(2026, 6, 18), asset_id="AST-101", used_by_email=SE["rashid"],
         sav_id="204551", account_name=_acct("204551"), deal_id="006UAE00101AAK",
         idea_id=None, activity_id=None, outcome_note="Partner workshop rerun (PTR-101)"),
    dict(usage_id=4, used_date=D(2026, 5, 22), asset_id="AST-104", used_by_email=SE["lena"],
         sav_id="198230", account_name=_acct("198230"), deal_id="006UAE00103ACD",
         idea_id=None, activity_id=23, outcome_note="Zoning workshop anchor design"),
]

ENABLEMENT_SESSIONS = [
    dict(session_id=1, session_date=D(2026, 6, 23), topic="SOC sizing masterclass",
         audience="se", presenter_email=BE_LEAD["youssef"], asset_id=None,
         partner_id=None, attendees_count=9, notes="Adopted for the Al Noor SOC proposal",
         status="delivered"),
    dict(session_id=2, session_date=D(2026, 6, 12), topic="OT segmentation delivery patterns",
         audience="partner", presenter_email=SE["lena"], asset_id="AST-104",
         partner_id="PTR-104", attendees_count=6, notes="Feedback #1 remediation session",
         status="delivered"),
    dict(session_id=3, session_date=D(2026, 6, 2), topic="Observability for utilities",
         audience="mixed", presenter_email=BE_LEAD["priya"], asset_id=None,
         partner_id=None, attendees_count=14, notes="Two reusable dashboards published",
         status="delivered"),
    # v0.3: the calendar half of "enablement calendar" — planned future sessions
    dict(session_id=4, session_date=D(2026, 7, 16), topic="Wi-Fi 7 high-density design clinic",
         audience="se", presenter_email=BE_LEAD["khalifa"], asset_id="AST-102",
         partner_id=None, attendees_count=None, notes="Campus patterns from the Crescent PoV",
         status="planned"),
    dict(session_id=5, session_date=D(2026, 7, 23), topic="AI infrastructure sizing foundations",
         audience="mixed", presenter_email=BE_LEAD["priya"], asset_id=None,
         partner_id="PTR-102", attendees_count=None,
         notes="Closes partner gap 9 (AI infrastructure sizing)", status="planned"),
]

# learning_paths — Engine 4 zero-to-hero paths stringing assets together (v0.3)
LEARNING_PATHS = [
    dict(path_id=1, title="Zero to Hero: OT Security", be_tag="security",
         target_audience="se",
         description="From OT/IT convergence basics to running a segmentation workshop solo",
         steps="1) OT fundamentals brief 2) Shadow a zoning workshop 3) Deliver AST-104 walkthrough 4) Lead a customer workshop",
         asset_ids="AST-104", owner_email=BE_LEAD["youssef"], status="live"),
    dict(path_id=2, title="Campus Networking Foundations", be_tag="enterprise_networking",
         target_audience="se",
         description="Design and defend a smart-campus backbone end to end",
         steps="1) Campus design theory 2) Study the Crescent PoV readout 3) Run AST-102 in a lab 4) Co-present a customer demo",
         asset_ids="AST-102", owner_email=BE_LEAD["khalifa"], status="live"),
    dict(path_id=3, title="SD-WAN Competitive Mastery", be_tag="enterprise_networking",
         target_audience="partner",
         description="Win SD-WAN bake-offs against regional integrators",
         steps="1) Competitive landscape brief 2) TCO-over-3y framing drill 3) Bake-off simulation with AST-103",
         asset_ids="AST-103", owner_email=SE["lena"], status="needs_refresh"),
    dict(path_id=4, title="Data Center Delivery for Partners", be_tag="data_center",
         target_audience="partner",
         description="Partner track: from BoM validation to failover-demo delivery",
         steps="1) DC architecture primer 2) BoM validation clinic 3) Run AST-101 with an SE shadow",
         asset_ids="AST-101", owner_email=BE_LEAD["priya"], status="live"),
    dict(path_id=5, title="Observability Practitioner Path", be_tag="observability",
         target_audience="se",
         description="Stand up telemetry PoVs and analytics readouts without BE support",
         steps="1) Platform fundamentals 2) Reuse the utilities dashboards 3) Scope a PoV with AST-102 patterns",
         asset_ids="AST-102", owner_email=BE_LEAD["priya"], status="draft"),
    dict(path_id=6, title="AI Infrastructure Onboarding", be_tag="ai_infrastructure",
         target_audience="mixed",
         description="Sizing, fabric, and positioning for the AI funding wave",
         steps="1) GPU cluster sizing basics 2) Non-blocking fabric lab 3) Shadow the Crescent AI lab pursuit",
         asset_ids=None, owner_email=SE["vikram"], status="draft"),
]

# win_stories — Engine 4 "how we won" knowledge; feeds Engine 6's wins wall (v0.3)
WIN_STORIES = [
    dict(win_id=1, win_date=D(2026, 4, 20), sav_id="198230", deal_id="006UAE00118ATU",
         vertical="energy_oil_gas", be_tags="security", competitor="SecureField Labs",
         strategy_summary="Hands-on cyber range beat a paper proposal — OT team experienced attacks live, services attach followed",
         applied_asset_ids="AST-104", author_email=SE["lena"], reusable=True),
    dict(win_id=2, win_date=D(2026, 3, 28), sav_id="204551", deal_id="006UAE00114APR",
         vertical="banking_finance", be_tags="enterprise_networking", competitor="VertexNet Solutions",
         strategy_summary="Branch-in-a-box staging demo cut projected rollout time 40% vs competitor's phased plan",
         applied_asset_ids="AST-101", author_email=SE["rashid"], reusable=True),
    dict(win_id=3, win_date=D(2026, 4, 12), sav_id="412006", deal_id="006UAE00113ANQ",
         vertical="hospitality", be_tags="enterprise_networking", competitor="ClearWave Communications",
         strategy_summary="Guest-experience angle: positioned Wi-Fi as revenue (upsell analytics) not cost — GM sponsored the deal",
         applied_asset_ids=None, author_email=SE["sara"], reusable=True),
    dict(win_id=4, win_date=D(2026, 6, 10), sav_id="390215", deal_id=None,
         vertical="retail", be_tags="enterprise_networking", competitor=None,
         strategy_summary="Partner-led instant-connectivity kit for pop-up stores; internal-funnel win, never entered SFDC",
         applied_asset_ids="AST-103", author_email=SE["lena"], reusable=True),
    dict(win_id=5, win_date=D(2026, 2, 14), sav_id="150342", deal_id=None,
         vertical="government", be_tags="collaboration", competitor="Unify Digital",
         strategy_summary="Arabic-first contact-center demo with live accessibility features swung the evaluation committee",
         applied_asset_ids=None, author_email=SE["rashid"], reusable=False),
    dict(win_id=6, win_date=D(2026, 1, 30), sav_id="305112", deal_id=None,
         vertical="healthcare", be_tags="data_center", competitor="CoreStack Systems",
         strategy_summary="Clinical-uptime evidence pack (failover math per ward) answered the CMO's only question",
         applied_asset_ids="AST-101", author_email=SE["sara"], reusable=True),
    dict(win_id=7, win_date=D(2026, 3, 5), sav_id="287449", deal_id=None,
         vertical="education", be_tags="enterprise_networking; observability", competitor=None,
         strategy_summary="Exam-day surge story (from prevention pattern 2) proved we understood their worst day",
         applied_asset_ids="AST-102", author_email=SE["vikram"], reusable=True),
    dict(win_id=8, win_date=D(2026, 5, 30), sav_id="275890", deal_id=None,
         vertical="utilities", be_tags="iot_industrial", competitor="GridSense Automation",
         strategy_summary="Substation pilot scoped as compliance evidence, not tech trial — regulator language won the room",
         applied_asset_ids="AST-104", author_email=SE["lena"], reusable=True),
]
for _r in WIN_STORIES:
    _r["account_name"] = _acct(_r["sav_id"])

EVENTS = [
    dict(event_id="EVT-101", event_name="Future Energy Forum 2026", event_type="conference",
         start_date=D(2026, 6, 29), end_date=D(2026, 6, 30), location="Abu Dhabi",
         owner_se_email=SE["lena"], partner_led=False, partner_id=None,
         featured_asset_ids="AST-104", target_verticals="energy_oil_gas; utilities",
         status="done"),
    dict(event_id="EVT-102", event_name="GITEX 2026 — SE booth", event_type="conference",
         start_date=D(2026, 10, 12), end_date=D(2026, 10, 16), location="Dubai",
         owner_se_email=SE["rashid"], partner_led=False, partner_id=None,
         featured_asset_ids="AST-101; AST-102", target_verticals="banking_finance; government",
         status="planned"),
    dict(event_id="EVT-103", event_name="Banking security DTC journey", event_type="dtc_journey",
         start_date=D(2026, 6, 15), end_date=None, location="Dubai office",
         owner_se_email=SE["sara"], partner_led=True, partner_id="PTR-103",
         featured_asset_ids="AST-101", target_verticals="banking_finance",
         status="done"),
    # Daily Brief demo (2026-07-20): the PAST Gitex the open captures came
    # from (EVT-102, GITEX 2026, stays 'planned' = the event being prepared).
    dict(event_id="EVT-104", event_name="GITEX Africa 2026", event_type="conference",
         start_date=D(2026, 5, 18), end_date=D(2026, 5, 20), location="Marrakech",
         owner_se_email=SE["ghajjar"], partner_led=False, partner_id=None,
         featured_asset_ids="AST-101", target_verticals="banking_finance; retail",
         status="done"),
]

EVENT_CAPTURES = [
    dict(capture_id=1, event_id="EVT-101", captured_date=D(2026, 6, 30),
         contact_name="Refinery network lead", contact_org="Falcon Energy Holdings",
         sav_id="198230", account_name=_acct("198230"),
         interest_summary="Predictive network ops for refinery uptime",
         owning_se_email=SE["lena"], follow_up_status="converted",
         converted_idea_id=12, converted_deal_id=None, member_id=None,
         next_step="Idea 12 logged; follow-up call booked", next_step_due=D(2026, 7, 8)),
    dict(capture_id=2, event_id="EVT-101", captured_date=D(2026, 6, 30),
         contact_name="Grid ops engineer", contact_org="Meridian Utilities",
         sav_id="275890", account_name=_acct("275890"),
         interest_summary="Substation telemetry expansion beyond the pilot",
         owning_se_email=SE["lena"], follow_up_status="contacted",
         converted_idea_id=None, converted_deal_id=None, member_id=None,
         next_step="Share pilot scorecard", next_step_due=D(2026, 7, 9)),
    dict(capture_id=3, event_id="EVT-103", captured_date=D(2026, 6, 15),
         contact_name="Independent security advisor", contact_org="Sahm Advisory",
         sav_id=None, account_name=None,
         interest_summary="Wants joint zero-trust briefings for banking clients",
         owning_se_email=SE["sara"], follow_up_status="workshop_scheduled",
         converted_idea_id=None, converted_deal_id=None, member_id="MBR-101",
         next_step="Co-host zero-trust briefing", next_step_due=D(2026, 7, 16)),
    # ── Daily Brief demo (2026-07-20): the demo SE's THREE open activities ──
    # (open = follow_up_status not in converted/dropped). Capture 4 is THE
    # "Microsegmentation in Containerized Environment" beat: deadline 3 days
    # out -> red/orange on the dashboard gantt; turn 2 logs the presentation.
    dict(capture_id=4, event_id="EVT-104", captured_date=D(2026, 5, 20),
         contact_name="Head of Platform Engineering", contact_org="Al Noor Technologies",
         sav_id="233212", account_name=_acct("233212"),
         interest_summary="Microsegmentation in Containerized Environment",
         owning_se_email=SE["ghajjar"], follow_up_status="workshop_scheduled",
         converted_idea_id=None, converted_deal_id=None, member_id=None,
         next_step="Prepare technical deep-dive for the platform team",
         next_step_due=D(2026, 7, 9)),
    dict(capture_id=5, event_id="EVT-104", captured_date=D(2026, 5, 20),
         contact_name="IT Security Director", contact_org="Bank Alpha",
         sav_id="612001", account_name=_acct("612001"),
         interest_summary="Identity services resilience review",
         owning_se_email=SE["ghajjar"], follow_up_status="contacted",
         converted_idea_id=None, converted_deal_id=None, member_id=None,
         next_step="Share ISE HA design references", next_step_due=D(2026, 7, 20)),
    dict(capture_id=6, event_id="EVT-104", captured_date=D(2026, 5, 20),
         contact_name="Network Transformation Lead", contact_org="Retail Co",
         sav_id="618377", account_name=_acct("618377"),
         interest_summary="Branch LAN modernization roadmap",
         owning_se_email=SE["ghajjar"], follow_up_status="pov",
         converted_idea_id=None, converted_deal_id=None, member_id=None,
         next_step="Scope PoV for the flagship store", next_step_due=D(2026, 8, 5)),
]

# event_invites — Engine 5's segmentation model (v0.3). Invites 1/2/9 are the
# attended-and-captured rows (capture_id set); several 'attended' rows have NO
# capture yet -> capture-followup rule demo fodder.
_INV = [
    # (id, event, contact, org, role, sav, segment, intent, relevance, invited_by, rsvp, capture_id)
    (1,  "EVT-101", "Refinery network lead", "Falcon Energy Holdings", "Network Lead", "198230",
     "technical_decision_maker", "pipeline_creation",
     "Owns refinery network budget; AI-ops keynote fit", SE["lena"], "attended", 1),
    (2,  "EVT-101", "Grid ops engineer", "Meridian Utilities", "Operations Engineer", "275890",
     "operations", "pipeline_creation",
     "Runs the substation pilot day-to-day", SE["lena"], "attended", 2),
    (3,  "EVT-101", "Group CIO", "Falcon Energy Holdings", "CIO", "198230",
     "executive", "relationship",
     "Exec sponsor for the OT programme", AM["nadia"], "attended", None),
    (4,  "EVT-101", "OT security manager", "Falcon Energy Holdings", "OT Security Manager", "198230",
     "operations", "education",
     "Zoning workshop attendee; keep warm", SE["lena"], "no_show", None),
    (5,  "EVT-101", "Utilities strategy director", "Meridian Utilities", "Strategy Director", "275890",
     "executive", "relationship",
     "Renewal-risk account; needed exec touch", AM["james"], "declined", None),
    (6,  "EVT-101", "Independent OT consultant", "Sahm Advisory", "Principal Consultant", None,
     "community", "relationship",
     "Advises two utilities accounts", SE["lena"], "attended", None),
    (7,  "EVT-101", "Partner SE lead", "Orbit Integration", "SE Lead", None,
     "partner", "partner_activation",
     "Joint OT pursuits; wants the AI-ops story", SE["vikram"], "attended", None),
    (8,  "EVT-101", "Logistics IT architect", "Al Bahr Logistics", "IT Architect", "356781",
     "architect", "education",
     "Cold-chain idea qualifying; forum content relevant", SE["vikram"], "no_show", None),
    (9,  "EVT-103", "Independent security advisor", "Sahm Advisory", "Security Advisor", None,
     "community", "relationship",
     "Banking-client advisor; potential co-host", SE["sara"], "attended", 3),
    (10, "EVT-103", "Head of security architecture", "Al Noor Banking Group", "Security Architect", "204551",
     "architect", "pipeline_creation",
     "SOC modernization evaluation team", SE["rashid"], "attended", None),
    (11, "EVT-103", "Fraud platform lead", "Al Noor Banking Group", "Platform Lead", "204551",
     "technical_decision_maker", "education",
     "Fraud analytics infra deal forming", SE["rashid"], "attended", None),
    (12, "EVT-103", "Partner account architect", "BlueSummit Networks", "Account Architect", None,
     "partner", "partner_activation",
     "Co-delivered the DTC journey", SE["sara"], "attended", None),
    (13, "EVT-103", "Infrastructure director", "Emirates Credit Bureau", "Infrastructure Director", None,
     "executive", "pipeline_creation",
     "Prospect logo for the banking security series", AM["tariq"], "declined", None),
    (14, "EVT-102", "Group CIO", "Al Noor Banking Group", "CIO", "204551",
     "executive", "relationship",
     "Anchor customer; GITEX exec suite slot", AM["tariq"], "invited", None),
    (15, "EVT-102", "Digital platforms director", "Gulf Digital Authority", "Platforms Director", "150342",
     "executive", "pipeline_creation",
     "Gov cloud security zone in proposal", AM["nadia"], "accepted", None),
    (16, "EVT-102", "Cloud architect", "Gulf Digital Authority", "Cloud Architect", "150342",
     "architect", "education",
     "Zero-trust reference architecture follower", SE["rashid"], "invited", None),
    (17, "EVT-102", "Innovation lead", "Sandstone Properties", "Innovation Lead", "428117",
     "technical_decision_maker", "pipeline_creation",
     "Smart-building ops centre idea in qualification", SE["sara"], "accepted", None),
    (18, "EVT-102", "Partner CTO", "Al Dhafra Technologies", "CTO", None,
     "partner", "partner_activation",
     "Joint booth demos planned", SE["rashid"], "invited", None),
]
EVENT_INVITES = [
    dict(invite_id=i, event_id=evt, contact_name=contact, contact_org=org, contact_role=role,
         sav_id=sav, account_name=_acct(sav) if sav else None, segment=segment, intent=intent,
         relevance_note=relevance, invited_by_email=by, rsvp_status=rsvp, capture_id=capture)
    for (i, evt, contact, org, role, sav, segment, intent, relevance, by, rsvp, capture) in _INV
]

INSIGHTS = [
    dict(insight_id=1, logged_date=D(2026, 6, 26), insight_type="competitive",
         verticals="retail", source_ref="Lost-deal review — Desert Rose warehouse",
         summary="Regional integrator bundling SD-WAN with financing undercut us on price",
         so_what="Refresh the SD-WAN bake-off card with TCO-over-3y framing",
         curator_email=SE["lena"], status="published",
         related_event_id=None, related_asset_id="AST-103"),
    dict(insight_id=2, logged_date=D(2026, 6, 30), insight_type="technology",
         verticals="energy_oil_gas; utilities", source_ref="Future Energy Forum keynotes",
         summary="Operators pushing AI-driven predictive maintenance into network scope",
         so_what="Position AI-ops narratives on refinery/grid pursuits now",
         curator_email=SE["lena"], status="curated",
         related_event_id="EVT-101", related_asset_id=None),
    dict(insight_id=3, logged_date=D(2026, 6, 10), insight_type="regulatory",
         verticals="banking_finance", source_ref="Central-bank operational resilience draft",
         summary="Draft rules tighten failover-evidence requirements for critical banking systems",
         so_what="Lead DC East conversations with compliance-evidence angle",
         curator_email=SE["rashid"], status="published",
         related_event_id=None, related_asset_id=None),
    dict(insight_id=4, logged_date=D(2026, 6, 26), insight_type="market",
         verticals="healthcare", source_ref="Regional health-tech investment announcements",
         summary="Two hospital groups announced digital-wing expansions with dedicated infra budgets",
         so_what="Time healthcare pursuits to the announced budget cycles",
         curator_email=SE["sara"], status="new",
         related_event_id=None, related_asset_id=None),
    # ^ 'new' 10 days on 2026-07-06 -> insight-uncurated rule demo (7d SLA)
    # Daily Brief demo (2026-07-20): the microsegmentation signal behind the
    # related news story (publication 5) and the AST-105 demo.
    dict(insight_id=5, logged_date=D(2026, 7, 3), insight_type="technology",
         verticals="banking_finance; telco_service_provider",
         source_ref="GITEX Africa follow-ups + container platform vendor briefings",
         summary="Container microsegmentation moving from evaluation to budgeted projects in regional banks and platform teams",
         so_what="Lead with the container microsegmentation demo (AST-105) on containerized-workload accounts",
         curator_email=SE["ghajjar"], status="published",
         related_event_id="EVT-104", related_asset_id="AST-105"),
]

# campaigns — Engine 6 series with lifecycle + cadence (v0.3)
CAMPAIGNS = [
    dict(campaign_id=1, campaign_name="Banking Resilience Briefing Series",
         campaign_type="customer_webinar_series", target_verticals="banking_finance",
         target_audience="mixed", start_date=D(2026, 6, 1), end_date=None,
         cadence="monthly", owner_email=SE["rashid"], related_event_id="EVT-103",
         status="running", outcome_summary=None),
    dict(campaign_id=2, campaign_name="Field Brief Newsletter",
         campaign_type="newsletter", target_verticals=None,
         target_audience="se", start_date=D(2026, 5, 1), end_date=None,
         cadence="biweekly", owner_email=SE["rashid"], related_event_id=None,
         status="running", outcome_summary=None),
    dict(campaign_id=3, campaign_name="GITEX Countdown Push",
         campaign_type="event_promo", target_verticals="banking_finance; government",
         target_audience="mixed", start_date=D(2026, 9, 1), end_date=D(2026, 10, 16),
         cadence="weekly", owner_email=SE["rashid"], related_event_id="EVT-102",
         status="planned", outcome_summary=None),
    dict(campaign_id=4, campaign_name="OT Security Insights Series",
         campaign_type="internal_series", target_verticals="energy_oil_gas; utilities",
         target_audience="se", start_date=D(2026, 4, 15), end_date=None,
         cadence="monthly", owner_email=SE["lena"], related_event_id="EVT-101",
         status="running", outcome_summary=None),
    dict(campaign_id=5, campaign_name="Healthcare Innovation Webinars",
         campaign_type="customer_webinar_series", target_verticals="healthcare",
         target_audience="mixed", start_date=D(2026, 2, 1), end_date=D(2026, 5, 31),
         cadence="monthly", owner_email=SE["sara"], related_event_id=None,
         status="done", outcome_summary="4 webinars held; 2 PoV requests; 1 creation idea logged"),
    dict(campaign_id=6, campaign_name="Partner Skills Spotlight",
         campaign_type="internal_series", target_verticals=None,
         target_audience="partner", start_date=D(2026, 3, 1), end_date=D(2026, 4, 30),
         cadence="biweekly", owner_email=SE["vikram"], related_event_id=None,
         status="cancelled", outcome_summary="Superseded by the Engine 4 enablement calendar"),
]

_PUB = f"{_SITE}/SitePages"

PUBLICATIONS = [
    dict(publication_id=1, publish_date=D(2026, 7, 1), channel="newsletter",
         title="Field brief: resilience rules are coming for banking DCs",
         audience="mixed", author_email=SE["rashid"],
         related_insight_id=3, related_event_id=None, campaign_id=2,
         url=f"{_PUB}/field-brief-banking-dc-resilience.aspx"),
    dict(publication_id=2, publish_date=D(2026, 6, 17), channel="internal_space",
         title="DTC journey recap: banking security walkthrough",
         audience="se", author_email=SE["sara"],
         related_insight_id=None, related_event_id="EVT-103", campaign_id=1,
         url=f"{_PUB}/dtc-recap-banking-security.aspx"),
    dict(publication_id=3, publish_date=D(2026, 6, 20), channel="webinar",
         title="OT security insights #2: AI-ops signals from the forum floor",
         audience="se", author_email=SE["lena"],
         related_insight_id=2, related_event_id="EVT-101", campaign_id=4,
         url=f"{_PUB}/ot-security-insights-2.aspx"),
    dict(publication_id=4, publish_date=D(2026, 5, 18), channel="webinar",
         title="OT security insights #1: segmentation lessons from the field",
         audience="se", author_email=SE["lena"],
         related_insight_id=None, related_event_id=None, campaign_id=4,
         url=f"{_PUB}/ot-security-insights-1.aspx"),
    # ── Daily Brief demo (2026-07-20): the "3 news stories published" while
    # you were gone (all within 3 days of the anchor); #5 is the
    # microsegmentation-related article the bot offers in turn 3.
    dict(publication_id=5, publish_date=D(2026, 7, 5), channel="newsletter",
         title="Microsegmentation in containerized environments: field notes from GITEX Africa",
         audience="mixed", author_email=SE["ghajjar"],
         related_insight_id=5, related_event_id="EVT-104", campaign_id=2,
         url=f"{_PUB}/microsegmentation-containerized-field-notes.aspx"),
    dict(publication_id=6, publish_date=D(2026, 7, 4), channel="internal_space",
         title="Zero-trust wins: regional quarter roundup",
         audience="se", author_email=SE["rashid"],
         related_insight_id=None, related_event_id=None, campaign_id=2,
         url=f"{_PUB}/zero-trust-quarter-roundup.aspx"),
    dict(publication_id=7, publish_date=D(2026, 7, 5), channel="external_post",
         title="AI-assisted network operations: what changed this quarter",
         audience="mixed", author_email=SE["lena"],
         related_insight_id=2, related_event_id=None, campaign_id=4,
         url=f"{_PUB}/ai-assisted-netops-quarter.aspx"),
]

VERTICAL_PACKS = [
    dict(pack_id=1, vertical="banking_finance", title="Banking walk-in story v2",
         business_drivers="Operational resilience mandates; fraud analytics; branch cost pressure",
         architecture_patterns="Dual-DC active/active; zero-trust branch; SOC consolidation",
         operational_notes="Regulator evidence packs; change freezes around quarter close",
         owner_email=SE["rashid"], last_updated=D(2026, 6, 20), status="live"),
    dict(pack_id=2, vertical="energy_oil_gas", title="Energy & OT walk-in story",
         business_drivers="Uptime economics; OT/IT convergence; decarbonisation telemetry",
         architecture_patterns="OT segmentation zones; ruggedised edge; predictive ops",
         operational_notes="Hazardous-area constraints; vendor change windows",
         owner_email=SE["lena"], last_updated=D(2026, 6, 28), status="live"),
    dict(pack_id=3, vertical="government", title="Gov digital services pack",
         business_drivers="Citizen-service SLAs; sovereignty; national platform programmes",
         architecture_patterns="Sovereign cloud zones; zero-trust portals",
         operational_notes="Clearance-driven access; long procurement cycles",
         owner_email=SE["rashid"], last_updated=D(2026, 6, 5), status="draft"),
    dict(pack_id=4, vertical="healthcare", title="Healthcare walk-in story",
         business_drivers="Clinical uptime; patient experience; digital-wing expansion budgets",
         architecture_patterns="Clinical-grade wireless; medical IoT visibility; segmented biomed zones",
         operational_notes="Change windows around clinical hours; biomed vendor coordination",
         owner_email=SE["sara"], last_updated=D(2025, 12, 18), status="live"),
    # ^ live pack 200 days stale on 2026-07-06 -> pack-stale rule demo (180d SLA)
]

USE_CASE_CARDS = [
    dict(card_id=1, vertical="banking_finance", use_case="Branch micro-segmentation",
         value_story="Contain lateral movement across 100+ branches without re-architecting WAN",
         be_tags="security; enterprise_networking", demo_asset_id="AST-101",
         reference_sav_id="204551", pack_id=1, owner_email=SE["rashid"]),
    dict(card_id=2, vertical="energy_oil_gas", use_case="Predictive refinery network ops",
         value_story="Cut unplanned downtime by correlating network + OT telemetry",
         be_tags="ai_infrastructure; observability", demo_asset_id=None,
         reference_sav_id="198230", pack_id=2, owner_email=SE["lena"]),
    dict(card_id=3, vertical="education", use_case="Exam-day surge readiness",
         value_story="Zero auth storms on high-density days with staged profiles",
         be_tags="enterprise_networking", demo_asset_id="AST-102",
         reference_sav_id="287449", pack_id=None, owner_email=SE["vikram"]),
]

# pack_usage — Engine 7 usage telemetry: where vertical knowledge got applied (v0.3).
# Usage 2 is the golden-thread row: pack 2 -> EVT-101 booth -> idea 12.
_PU = [
    # (id, date, pack, card, by, context, sav, deal, idea, outcome)
    (1,  D(2026, 7, 1),  1, 1,    SE["rashid"],       "pursuit",    "204551", "006UAE00102ABQ", None,
     "SOC proposal framed with the compliance-evidence angle"),
    (2,  D(2026, 6, 30), 2, 2,    SE["lena"],         "event",      "198230", None, 12,
     "Walk-in story anchored the Future Energy Forum booth chat that became idea 12"),
    (3,  D(2026, 5, 22), 2, None, SE["lena"],         "workshop",   "198230", "006UAE00103ACD", None,
     "Zoning workshop opener for the OT security team"),
    (4,  D(2026, 6, 11), 1, None, SE["rashid"],       "walk_in",    "204551", "006UAE00101AAK", None,
     "Regulator-evidence talk track in the DC East procurement meeting"),
    (5,  D(2026, 5, 26), 3, None, SE["rashid"],       "pursuit",    "150342", "006UAE00110AKM", None,
     "Sovereign-cloud drivers section reused in proposal v1"),
    (6,  D(2026, 6, 25), 1, 1,    SE["sara"],         "enablement", None, None, None,
     "Banking micro-segmentation module in the DTC journey deck"),
    (7,  D(2026, 6, 19), 2, 2,    SE["vikram"],       "workshop",   "356781", None, 8,
     "OT convergence story opened the cold-chain discovery workshop"),
    (8,  D(2026, 5, 15), 4, None, SE["sara"],         "walk_in",    "305112", None, None,
     "Health pack used in intro meeting — content visibly dated, refresh flagged"),
    (9,  D(2026, 7, 1),  3, None, SE["rashid"],       "workshop",   "150342", None, 6,
     "Zero-trust whiteboard leaned on the gov pack's portal patterns"),
    (10, D(2026, 6, 26), 1, None, BE_LEAD["youssef"], "enablement", "204551", None, None,
     "BE review prep: business-driver refresh for the account team"),
    (11, D(2026, 6, 29), 2, 2,    SE["lena"],         "event",      "275890", None, None,
     "Grid ops booth conversation used the predictive-ops pattern"),
    (12, D(2026, 3, 10), 1, 1,    SE["rashid"],       "pursuit",    "204551", "006UAE00114APR", None,
     "Branch-refresh pursuit support — carried into the FY26Q3 win"),
]
PACK_USAGE = [
    dict(usage_id=i, used_date=d, pack_id=pack, card_id=card, used_by_email=by,
         context=ctx, sav_id=sav, deal_id=deal, idea_id=idea, outcome_note=note)
    for (i, d, pack, card, by, ctx, sav, deal, idea, note) in _PU
]

MEMBERS = [
    dict(member_id="MBR-101", full_name="Samir Qureshi", org_name="Sahm Advisory",
         member_type="consultant", partner_id=None, certifications="CISSP",
         skills_be_tags="security", verticals="banking_finance; government",
         city="Dubai", engagement_score=8, owner_se_email=SE["rashid"], active=True,
         community_ids="CMTY-001; CMTY-005"),
    dict(member_id="MBR-102", full_name="Elena Petrova", org_name="Al Dhafra Technologies",
         member_type="certified_expert", partner_id="PTR-101", certifications="CCIE EI",
         skills_be_tags="enterprise_networking; data_center", verticals="banking_finance",
         city="Abu Dhabi", engagement_score=7, owner_se_email=SE["rashid"], active=True,
         community_ids="CMTY-003"),
    dict(member_id="MBR-103", full_name="Faisal Rahman", org_name="Al Noor Banking Group",
         member_type="champion", partner_id=None, certifications="CCNP Security",
         skills_be_tags="security", verticals="banking_finance",
         city="Dubai", engagement_score=9, owner_se_email=SE["rashid"], active=True,
         community_ids="CMTY-001; CMTY-004"),
    dict(member_id="MBR-104", full_name="Dmitri Volkov", org_name="Orbit Integration",
         member_type="contractor", partner_id="PTR-104", certifications="CCNP, IoT specialist",
         skills_be_tags="iot_industrial; observability", verticals="transport_logistics; utilities",
         city="Dubai", engagement_score=6, owner_se_email=SE["vikram"], active=True,
         community_ids="CMTY-002"),
]

INFLUENCE_EVENTS = [
    dict(influence_id=1, influence_date=D(2026, 6, 14), member_id="MBR-101",
         sav_id="150342", account_name=_acct("150342"),
         description="Advised the directorate to shortlist zero-trust for citizen portals",
         related_idea_id=6, related_deal_id=None, related_event_id=None,
         recorded_by_email=SE["rashid"]),
    dict(influence_id=2, influence_date=D(2026, 6, 15), member_id="MBR-103",
         sav_id="204551", account_name=_acct("204551"),
         description="Championed SOC modernization to the CISO after the DTC journey",
         related_idea_id=None, related_deal_id="006UAE00102ABQ", related_event_id="EVT-103",
         recorded_by_email=SE["sara"]),
    dict(influence_id=3, influence_date=D(2026, 6, 8), member_id="MBR-104",
         sav_id="356781", account_name=_acct("356781"),
         description="Flagged crane RF layout risk before rollout scale-up",
         related_idea_id=None, related_deal_id="006UAE00108AHK", related_event_id=None,
         recorded_by_email=SE["vikram"]),
]

# ---------------------------------------------------------------------------
# communities + community_sessions — Engine 10's community entities (v0.3).
# CMTY-003 is active with its last session 62 days back -> cadence-gap rule demo.
# ---------------------------------------------------------------------------
COMMUNITIES = [
    dict(community_id="CMTY-001", community_name="Security Advisors Circle",
         community_type="mixed", webex_space_name="UAE Security Advisors",
         cadence="monthly", owner_se_email=SE["rashid"], member_count=14, active=True,
         charter_note="Cross-org security practitioners, champions, and advisors"),
    dict(community_id="CMTY-002", community_name="OT & Industrial IoT Guild",
         community_type="contractors", webex_space_name="UAE OT-IoT Guild",
         cadence="biweekly", owner_se_email=SE["vikram"], member_count=9, active=True,
         charter_note="Field engineers and contractors working OT/IoT deployments"),
    dict(community_id="CMTY-003", community_name="Partner Certified Experts Forum",
         community_type="certified_experts", webex_space_name="UAE Certified Experts",
         cadence="monthly", owner_se_email=SE["lena"], member_count=11, active=True,
         charter_note="CCIE/CCNP holders across partner organisations"),
    dict(community_id="CMTY-004", community_name="Banking Technology Champions",
         community_type="champions", webex_space_name="UAE Banking Tech Champions",
         cadence="quarterly", owner_se_email=SE["sara"], member_count=7, active=True,
         charter_note="Customer-side champions in banking and finance accounts"),
    dict(community_id="CMTY-005", community_name="Independent Consultants Roundtable",
         community_type="consultants", webex_space_name=None,
         cadence="adhoc", owner_se_email=SE["lena"], member_count=5, active=False,
         charter_note="Paused for summer; relaunch planned for September"),
]

# Session 3 is the golden-thread row: MBR-101 presenting fed idea 6 (zero trust).
_CS = [
    # (id, community, date, topic, presenter_email, presenter_member, attendees, pull_through, event, idea)
    (1,  "CMTY-001", D(2026, 4, 16), "Ransomware tabletop: lessons from the region",
     SE["rashid"], None, 12, None, None, None),
    (2,  "CMTY-001", D(2026, 5, 14), "Zero-trust reference architectures compared",
     None, "MBR-102", 10, None, None, None),
    (3,  "CMTY-001", D(2026, 6, 18), "Zero trust for citizen portals",
     None, "MBR-101", 13,
     "Directorate whiteboard requested — fed funnel-creation idea 6", None, 6),
    (4,  "CMTY-001", D(2026, 7, 2), "SOC modernization war stories",
     SE["rashid"], None, 11, "Two members asked for the SOC sizing masterclass replay", None, None),
    (5,  "CMTY-002", D(2026, 6, 8), "Crane-row RF: what went wrong and how we caught it",
     None, "MBR-104", 8,
     "Fed prevention pattern review and partner gap 1 remediation", None, None),
    (6,  "CMTY-002", D(2026, 6, 22), "Cold-chain telemetry design clinic",
     SE["vikram"], None, 7, "Sharpened the cold-chain business case for idea 8", None, 8),
    (7,  "CMTY-002", D(2026, 7, 5), "Substation monitoring pilot readout",
     SE["lena"], None, 9, None, None, None),
    (8,  "CMTY-003", D(2026, 3, 30), "EVPN design clinic",
     None, "MBR-102", 9, None, None, None),
    (9,  "CMTY-003", D(2026, 5, 5), "CCIE study group: automation lab",
     None, "MBR-102", 8, None, None, None),
    # ^ last CMTY-003 session; 62 days before 2026-07-06 -> cadence-gap rule demo
    (10, "CMTY-004", D(2026, 4, 8), "Fraud analytics infrastructure roundtable",
     None, "MBR-103", 6,
     "Champion later drove SOC modernization to the CISO (influence 2)", None, None),
    (11, "CMTY-004", D(2026, 6, 15), "DTC journey debrief with champions",
     SE["sara"], None, 5, "Two champions volunteered for the GITEX exec suite", "EVT-103", None),
    (12, "CMTY-005", D(2026, 2, 20), "Advisory landscape roundtable",
     None, "MBR-101", 4, None, None, None),
]
COMMUNITY_SESSIONS = [
    dict(session_id=i, community_id=cmty, session_date=d, topic=topic,
         presenter_email=pres_email, presenter_member_id=pres_member,
         attendees_count=att, pull_through_note=pull, related_event_id=evt,
         related_idea_id=idea)
    for (i, cmty, d, topic, pres_email, pres_member, att, pull, evt, idea) in _CS
]

# ---------------------------------------------------------------------------
# Engine 9 — Operational AI & Automation (v0.3, new tenant). Hard usage
# telemetry comes from audit.events (P8-8); these sheets hold the human side.
# ---------------------------------------------------------------------------
AUTOMATION_USE_CASES = [
    dict(use_case_id=1, submitted_date=D(2026, 5, 4), title="Weekly funnel digest automation",
         problem_summary="Leads assemble the Monday funnel view by hand from three sheets",
         workflow_area="reporting", priority="high", est_time_saved_hrs_wk=3,
         status="adopted", sponsor_email=MANAGER["hassan"], notes="Became AIA-001"),
    dict(use_case_id=2, submitted_date=D(2026, 5, 6), title="Meeting recap drafts for customer calls",
         problem_summary="SEs lose 30+ minutes per call writing recaps and follow-ups",
         workflow_area="meeting_recaps", priority="high", est_time_saved_hrs_wk=4,
         status="pilot", sponsor_email=SE["rashid"], notes="Piloting with the banking accounts team"),
    dict(use_case_id=3, submitted_date=D(2026, 5, 12), title="TAC case follow-up chaser",
         problem_summary="Stalled TAC cases surface only when a customer escalates",
         workflow_area="follow_ups", priority="high", est_time_saved_hrs_wk=2.5,
         status="adopted", sponsor_email=SE["vikram"], notes="Became AIA-003; rules-engine backed"),
    dict(use_case_id=4, submitted_date=D(2026, 5, 20), title="SFDC export import and cleanup",
         problem_summary="Manual funnel refresh from raw SFDC exports takes an hour and drifts",
         workflow_area="data_entry", priority="medium", est_time_saved_hrs_wk=2,
         status="adopted", sponsor_email=SE["lena"], notes="Became AIA-004 over the import-map runner"),
    dict(use_case_id=5, submitted_date=D(2026, 5, 28), title="Competitive research summaries",
         problem_summary="Competitive signals scattered across notes; no digestible brief",
         workflow_area="research", priority="medium", est_time_saved_hrs_wk=1.5,
         status="building", sponsor_email=SE["lena"], notes=None),
    dict(use_case_id=6, submitted_date=D(2026, 6, 2), title="Proposal boilerplate drafting",
         problem_summary="Standard proposal sections rewritten from scratch each pursuit",
         workflow_area="drafting", priority="medium", est_time_saved_hrs_wk=3,
         status="pilot", sponsor_email=SE["sara"], notes="Paused pending better templates"),
    dict(use_case_id=7, submitted_date=D(2026, 6, 9), title="Event follow-up scheduler",
         problem_summary="Booth captures wait days before a follow-up lands in a calendar",
         workflow_area="scheduling", priority="low", est_time_saved_hrs_wk=1,
         status="proposed", sponsor_email=SE["sara"], notes=None),
    dict(use_case_id=8, submitted_date=D(2026, 6, 15), title="BE review pack generator",
         problem_summary="Assembling the account review pack takes a BE half a day",
         workflow_area="reporting", priority="medium", est_time_saved_hrs_wk=2,
         status="prioritized", sponsor_email=BE_LEAD["youssef"], notes=None),
    dict(use_case_id=9, submitted_date=D(2026, 6, 22), title="Partner scorecard refresh",
         problem_summary="Gap-closure progress compiled manually before every partner review",
         workflow_area="reporting", priority="low", est_time_saved_hrs_wk=1,
         status="proposed", sponsor_email=SE["vikram"], notes=None),
    dict(use_case_id=10, submitted_date=D(2026, 5, 8), title="Manual queue-depth reporting",
         problem_summary="Ops posted queue backlogs to the space by hand",
         workflow_area="reporting", priority="low", est_time_saved_hrs_wk=1,
         status="retired", sponsor_email=MANAGER["hassan"],
         notes="Replaced by platform telemetry dashboards (P8-8)"),
]

ASSISTANTS = [
    dict(assistant_id="AIA-001", name="Funnel Digest Bot",
         purpose="Posts the weekly funnel + activities digest to the governance space",
         trigger_type="scheduled", backing_prompt="digest_weekly", status="live",
         owner_email=MANAGER["hassan"], launched_date=D(2026, 5, 20), use_case_id=1),
    dict(assistant_id="AIA-002", name="Meeting Recap Drafter",
         purpose="Drafts customer-call recaps and follow-up actions from bullet notes",
         trigger_type="chat_command", backing_prompt="recap_draft", status="live",
         owner_email=SE["rashid"], launched_date=D(2026, 6, 10), use_case_id=2),
    dict(assistant_id="AIA-003", name="TAC Chaser",
         purpose="Nudges owners when critical TAC cases go silent past SLA",
         trigger_type="rule_driven", backing_prompt="tac_stall_nudge", status="live",
         owner_email=SE["vikram"], launched_date=D(2026, 5, 25), use_case_id=3),
    dict(assistant_id="AIA-004", name="SFDC Import Assistant",
         purpose="Runs the SFDC import map on demand and reports quarantines in chat",
         trigger_type="chat_command", backing_prompt="import_runner", status="live",
         owner_email=SE["lena"], launched_date=D(2026, 6, 1), use_case_id=4),
    # ^ live, last feedback 2026-06-16 (20 days) -> feedback-pulse rule demo (14d SLA)
    dict(assistant_id="AIA-005", name="Competitive Brief Writer",
         purpose="Summarises competitive signals into a one-page brief per vertical",
         trigger_type="chat_command", backing_prompt="competitive_brief", status="draft",
         owner_email=SE["lena"], launched_date=None, use_case_id=5),
    dict(assistant_id="AIA-006", name="Proposal Drafting Helper",
         purpose="Drafts standard proposal sections from deal context",
         trigger_type="chat_command", backing_prompt=None, status="paused",
         owner_email=SE["sara"], launched_date=D(2026, 6, 18), use_case_id=6),
]

_AF = [
    # (id, date, assistant, user, rating, minutes, comment)
    (1,  D(2026, 5, 27), "AIA-001", AM["tariq"], 5, 30, "Digest replaced my Monday spreadsheet trawl"),
    (2,  D(2026, 6, 3),  "AIA-001", AM["nadia"], 4, 20, None),
    (3,  D(2026, 6, 24), "AIA-001", MANAGER["hassan"], 5, 45, "Leadership view without chasing anyone"),
    (4,  D(2026, 7, 1),  "AIA-001", AM["james"], 4, 25, None),
    (5,  D(2026, 6, 12), "AIA-002", SE["rashid"], 4, 35, "Recap was ready before I left the car park"),
    (6,  D(2026, 6, 27), "AIA-002", SE["sara"], 3, 15, "Needs a cleaner attendee list to shine"),
    (7,  D(2026, 7, 3),  "AIA-002", SE["lena"], 4, 30, None),
    (8,  D(2026, 6, 5),  "AIA-003", SE["vikram"], 5, 40, "Caught the crane case going quiet"),
    (9,  D(2026, 6, 20), "AIA-003", SE["rashid"], 4, 20, None),
    (10, D(2026, 7, 2),  "AIA-003", CX["dana"], 5, 30, "Pinged me before the customer did"),
    (11, D(2026, 6, 10), "AIA-004", SE["lena"], 4, 60, "Quarantine report saved the manual diff"),
    (12, D(2026, 6, 16), "AIA-004", AM["tariq"], 3, 20, "Want a dry-run preview before it writes"),
    (13, D(2026, 6, 22), "AIA-006", SE["sara"], 2, 5, "Boilerplate too generic — paused it"),
    (14, D(2026, 6, 30), "AIA-001", SE["sara"], 5, 30, None),
]
ASSISTANT_FEEDBACK = [
    dict(feedback_id=i, feedback_date=d, assistant_id=aid, user_email=user,
         rating=rating, time_saved_minutes=minutes, comment=comment)
    for (i, d, aid, user, rating, minutes, comment) in _AF
]

TABLE_DATA = {
    "funnel": FUNNEL,
    "internal_funnel": INTERNAL_FUNNEL,
    "funnel_creation": FUNNEL_CREATION,
    "activities": ACTIVITIES,
    "be_planning": BE_PLANNING,
    "be_reviews": BE_REVIEWS,
    "tac_cases": TAC_CASES,
    "cx_engagements": CX_ENGAGEMENTS,
    "prevention_patterns": PREVENTION_PATTERNS,
    "handoffs": HANDOFFS,
    "partners": PARTNERS,
    "partner_motions": PARTNER_MOTIONS,
    "partner_feedback": PARTNER_FEEDBACK,
    "partner_gaps": PARTNER_GAPS,
    "assets": ASSETS,
    "asset_usage": ASSET_USAGE,
    "enablement_sessions": ENABLEMENT_SESSIONS,
    "learning_paths": LEARNING_PATHS,
    "win_stories": WIN_STORIES,
    "events": EVENTS,
    "event_captures": EVENT_CAPTURES,
    "event_invites": EVENT_INVITES,
    "insights": INSIGHTS,
    "publications": PUBLICATIONS,
    "campaigns": CAMPAIGNS,
    "vertical_packs": VERTICAL_PACKS,
    "use_case_cards": USE_CASE_CARDS,
    "pack_usage": PACK_USAGE,
    "automation_use_cases": AUTOMATION_USE_CASES,
    "assistants": ASSISTANTS,
    "assistant_feedback": ASSISTANT_FEEDBACK,
    "members": MEMBERS,
    "influence_events": INFLUENCE_EVENTS,
    "communities": COMMUNITIES,
    "community_sessions": COMMUNITY_SESSIONS,
}
