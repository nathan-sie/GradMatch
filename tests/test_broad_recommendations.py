"""All 83 programs enter actual shared recommendation tools and validated output."""
from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal
import json
import subprocess
import sys
from uuid import uuid4

import pytest
from streamlit.testing.v1 import AppTest

from gradmatch import admission_history
from gradmatch.agent import Execution, Task
from gradmatch.broad_catalog import build_broad_catalog, screen_program, finish_broad_result
from gradmatch.bootstrap import bootstrap_public_catalog
from gradmatch.catalog import load_seed
from gradmatch.config import load_settings
from gradmatch.constraints import check_constraints
from gradmatch.providers import ModelUnavailable, OpenAIProvider
from gradmatch.ranking import RankingDraft, PreliminaryRecommendationDraft
from gradmatch.schemas import Intake
from gradmatch.service import export_session, start_task
from gradmatch.session import Session, tiering_profile
from gradmatch.storage import PROJECT_ROOT
from gradmatch.validation import data_hash, validate_shortlist
from scripts.m5_fixtures import FixtureProvider

AS_OF=date(2026,11,21)
STANFORD='community-sss-stanford-mscs'


class BroadFixture(FixtureProvider):
    def generate(self,kind,purpose,payload,session):
        value=super().generate(kind,purpose,payload,session)
        if purpose=='rank' and payload.get('recommendation_scope')=='broad':
            ids=[pid for pid in payload['allowed_preliminary_program_ids'] if pid.startswith('community-')]
            ids.sort(key=lambda pid:(pid!=STANFORD,pid))
            value.suggestions=[PreliminaryRecommendationDraft(program_id=pid,reason_check_ids=['english','deadline','gre']) for pid in ids[:8]]
        return value


def run(session=None,strategy='react',provider=None,**kwargs):
    p,s=load_seed()
    return start_task(session or Session(profile=tiering_profile()),request_id=str(uuid4()),programs=p,sources=s,
        settings=replace(load_settings(),enabled=False,api_key=''),as_of=AS_OF,
        strategy=strategy,provider=provider,recommendation_scope='broad',**kwargs)


def screen(pid=STANFORD,profile=None,as_of=AS_OF,mutate=None):
    p,s=load_seed();pool,context=build_broad_catalog(p,s)
    profile=profile or tiering_profile()
    program=next(p for p in pool if p.program_id==pid)
    if mutate:mutate(context['entries'][pid]['facts'])
    report=check_constraints(profile,program,s,as_of=as_of)
    value=screen_program(profile,program,report,context,as_of=as_of)
    return value,{c['rule_id']:c for c in value['checks']}


def test_pool_has_83_exact_ids_without_changing_official_facts_or_registering_community_as_official():
    p,s=load_seed();before=data_hash(p,s);pool,ctx=build_broad_catalog(p,s)
    assert len(pool)==len({p.program_id for p in pool})==83
    assert sum(entry['officially_linked'] for entry in ctx['entries'].values()) == 24
    assert {item.program_id:item for item in pool if ctx['entries'][item.program_id]['officially_linked']}=={item.program_id:item for item in p}
    assert data_hash(p,s)==before
    assert all(not item.allowed_official_hosts and not item.field_sources for item in pool
               if not ctx['entries'][item.program_id]['officially_linked'])
    assert ctx['snapshot_date']=='2026-10-25'
    assert len(ctx['data_hash'])==64
    grades = ctx['opencs_grades']
    assert len(grades) == 68 and grades.keys() <= {item.program_id for item in pool}
    assert grades['community-ss-uiuc-mscs'] == 'S'
    assert grades['uiuc-mcs-urbana'] == 'A+'
    assert grades['ucsd-ms-cs-la-jolla'] == 'A'
    assert 'neu-mscs-boston' not in grades


def test_dp_programs_keep_exact_identity_and_use_new_official_evidence():
    programs, sources = load_seed()
    pool, context = build_broad_catalog(programs, sources)
    profile = tiering_profile()
    profile.gpa = profile.gpa.model_copy(update={"value": Decimal("3.8")})
    preview = admission_history.load_bundled_preview()
    comparison = preview.compare(profile)
    assert preview.programs.keys() <= {p.program_id for p in programs} & context['opencs_grades'].keys()
    new_ids = {
        'community-a-minus-brown-scmcs', 'community-b-plus-nwu-mscs',
        'community-ss-cmu-mscs', 'community-ss-uiuc-mscs',
    }
    assert new_ids <= comparison.ranking_options(new_ids, preview.fingerprint()).keys()
    cmu, checks = screen('community-ss-cmu-mscs', profile)
    assert cmu['next_listed_round'] == {
        'date': '2026-12-09', 'label': 'Final application, 3 p.m. Eastern', 'basis': 'reviewed_official',
    }
    assert checks['deadline']['basis'] == 'reviewed_official'
    nwu = next(p for p in pool if p.program_id == 'community-b-plus-nwu-mscs')
    report = check_constraints(profile, nwu, sources, as_of=AS_OF)
    assert report.tuition.upper_usd == 94648 and report.tuition.lower_usd is None


@pytest.mark.parametrize('strategy',['fixed','react','plan'])
def test_every_strategy_searches_checks_and_ranks_all_83_with_real_community_fields(strategy):
    provider=BroadFixture();session=Session(profile=tiering_profile())
    result=run(session,strategy,provider)
    assert result['catalog_program_count']==83 and len(result['retrieved_program_ids'])==83
    assert result['validation_passed'] and result['preliminary_recommendations']
    assert len(result['community_data_hash'])==len(result['recommendation_data_hash'])==64
    assert result['model_status']=='test_stub'
    assert STANFORD in {r['program_id'] for r in result['preliminary_recommendations']}
    payload=next(payload for purpose,payload in provider.calls if purpose=='rank')
    assert payload['recommendation_catalog_count']==83
    assert any(p['program_id']==STANFORD for p in payload['programs'])
    report=next(r for r in payload['preliminary_reports'] if r['program_id']==STANFORD)
    assert report['next_listed_round']['date']=='2026-12-08'
    assert any(r['test']=='toefl_120' and '90' in r['summary'] for r in report['reported_language'])
    assert all(r['personalized_tier'] is None for r in result['preliminary_recommendations'])
    assert export_session(session)['result']['recommendation_scope']=='broad'
    if strategy == "react":
        first_purpose, first_payload = provider.calls[0]
        assert first_purpose == "act"
        assert set(first_payload["retrieved_program_ids"]) == set(result["retrieved_program_ids"])
        first_tool = result["task_usage"]["tool_log"][0]
        assert first_tool["tool"] == "search_programs"
        assert first_tool["result"]["usage"]["model_calls"] == 0
    if strategy=='plan':assert session.agent_task.plan_state.revisions[-1]['status']=='completed'


def test_explicit_search_finds_a_program_outside_the_old_top_ten():
    p,s=load_seed();pool,ctx=build_broad_catalog(p,s)
    t=Task('react','snapshot',pool,s,json.loads((PROJECT_ROOT/'config/agent.json').read_text()),broad_context=ctx)
    driver=Execution(t,Session(profile=tiering_profile()),replace(load_settings(),enabled=False),AS_OF)
    r=driver.dispatch('search_programs',{'program_ids':[STANFORD],'limit':1})
    assert r['ok'] and r['data']['programs'][0]['program_id']==STANFORD
    assert r['data']['programs'][0]['community_application_details']['reported_rounds'][0]['date']=='2026-12-08'


@pytest.mark.parametrize("strategy", ["react", "plan"])
def test_general_assessment_checks_and_ranks_full_pool_despite_model_filters(strategy):
    class NarrowingFixture(BroadFixture):
        def generate(self, kind, purpose, payload, session):
            value = super().generate(kind, purpose, payload, session)
            if purpose == "act":
                if value.tool in {"check_constraints", "rank_programs"}:
                    args = json.loads(value.arguments_json)
                    args["program_ids"] = [STANFORD]
                    return value.model_copy(update={"arguments_json": json.dumps(args)})
            if purpose == "plan":
                for step in value.steps:
                    if step.tool in {"search_programs", "check_constraints", "rank_programs"}:
                        step.program_ids = [STANFORD]
            return value

    provider, session = NarrowingFixture(), Session(profile=tiering_profile())
    first = run(session, strategy, provider)
    updated = run(session, strategy, provider, message="Change my tuition budget to 50000.")
    assert first["task_id"] == updated["task_id"]
    for result in (first, updated):
        assert result["validation_passed"] and result["all_catalog_retrieved"]
        current = [event for event in result["task_usage"]["tool_log"]
                   if event["tool"] == "check_constraints" and event["profile_version"] == result["profile_version"]]
        assert set(result["retrieved_program_ids"]) == {
            report["program_id"] for report in current[-1]["result"]["data"]["reports"]
        }
        assert len(result["retrieved_program_ids"]) == 83
    assert all(payload["all_catalog_retrieved"] for purpose, payload in provider.calls if purpose == "rank")
    assert any(item["program_id"] == "cmu-msaii-pittsburgh" for item in updated["excluded"])


def test_score_concerns_block_preliminary_recommendations_without_turning_community_into_verified_rules():
    profile=tiering_profile();profile.english.total=80
    r,c=screen(profile=profile)
    assert c['english']['status']=='fail' and not r['eligible_for_preliminary']
    profile.english.total=110
    r,c=screen(profile=profile)
    assert c['english']['status']=='reported_floor_met' and c['english']['basis']=='community_reported'
    assert c['tuition']['status']=='unknown'


def test_recommended_scores_and_other_intakes_do_not_become_hard_minimum_passes():
    r,c=screen(mutate=lambda f:f['language'][0].update(kind='recommended',reported_total=None,summary='Recommended: 115'))
    assert c['english']['status']=='unknown' and r['eligible_for_preliminary']
    profile=tiering_profile();profile.intake=Intake(year=2028,term='fall')
    _,c=screen(profile=profile)
    assert c['english']['status']==c['deadline']['status']=='unknown'


@pytest.mark.parametrize('as_of,status',[(date(2026,12,7),'reported_date_available'),(date(2026,12,8),'unknown'),(date(2026,12,9),'fail')])
def test_reported_only_deadline_has_date_boundaries_and_keeps_cutoff_time_unknown(as_of,status):
    _,checks=screen(as_of=as_of)
    assert checks['deadline']['status']==status


def test_past_priority_or_scholarship_round_does_not_close_admission():
    for label in ['Priority deadline','Scholarship consideration deadline']:
        _,checks=screen(mutate=lambda f:f.update(rounds=[{'date':'2026-11-01','label':label}]))
        assert checks['deadline']['status']=='unknown'


def test_applicable_official_checks_override_a_conflicting_reported_score():
    pid='cmu-msaii-pittsburgh'
    _,checks=screen(pid=pid,mutate=lambda f:f['language'][0].update(reported_total='120'))
    assert checks['english']['basis']=='reviewed_official' and checks['english']['status']=='pass'


def test_blocked_halt_and_doctoral_routes_are_not_suggested():
    for pid in ['community-sss-mit-cse','community-sss-mit-eecs']:
        r,c=screen(pid=pid)
        assert not r['eligible_for_preliminary'] and c['availability']['status']=='fail'


@pytest.mark.parametrize('attack',['invented','unretrieved','blocked','duplicate','failed_reason'])
def test_validator_rejects_unsupported_preliminary_choices(attack):
    p,s=load_seed();pool,ctx=build_broad_catalog(p,s);profile=tiering_profile()
    selected=[next(p for p in pool if p.program_id==STANFORD)]
    base=validate_shortlist(None,profile,pool,selected,s,as_of=AS_OF)
    screens={p.program_id:screen_program(profile,p,check_constraints(profile,p,s,as_of=AS_OF),ctx,as_of=AS_OF) for p in selected}
    pid='invented' if attack=='invented' else 'community-sss-mit-eecs' if attack=='unretrieved' else STANFORD
    if attack=='blocked':screens[STANFORD]['eligible_for_preliminary']=False
    if attack=='failed_reason':screens[STANFORD]['checks'][2]['status']='fail'
    suggestion=dict(program_id=pid,reason_check_ids=['english'])
    draft=RankingDraft(profile_version=profile.profile_version,status='insufficient_evidence',recommendations=[],pending_order=[],observations=[],suggestions=[suggestion]*(2 if attack=='duplicate' else 1))
    result=finish_broad_result(base,draft,profile,pool,selected,ctx,screens)
    assert not result['validation_passed']


def test_budget_followup_rechecks_the_broad_pool_and_preserves_other_profile_fields():
    session=Session(profile=tiering_profile());initial=run(session)
    assert any(r['program_id']=='cmu-msaii-pittsburgh' for r in initial['preliminary_recommendations'])
    gpa=session.profile.gpa.model_dump();second=run(session,message='Change my tuition budget to 50000')
    assert second['catalog_program_count']==83 and second['profile_version']>initial['profile_version']
    assert all(r['program_id']!='cmu-msaii-pittsburgh' for r in second['preliminary_recommendations'])
    assert session.profile.gpa.model_dump()==gpa and not session.usage


def test_plan_and_rank_inputs_stay_compact_after_full_pool_checks():
    provider = BroadFixture()
    session = Session(profile=tiering_profile())
    first = run(session, strategy='plan', provider=provider)
    second = run(session, strategy='plan', provider=provider, message='Change my tuition budget to 50000')
    assert first['validation_passed'] and second['validation_passed']
    assert [purpose for purpose, _ in provider.calls] == ['plan', 'rank', 'plan', 'rank']
    for purpose, payload in provider.calls:
        # The provider wraps the serialized applicant input in a JSON request body.
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if purpose == 'plan':
            assert len(encoded) < 32_000
            assert len(payload['catalog_index']) == 83
        else:
            assert len(encoded) < 95_000
            stanford = next(row for row in payload['preliminary_reports'] if row['program_id'] == STANFORD)
            assert stanford['next_listed_round']['date'] == '2026-12-08'
            assert stanford['reported_language'] and stanford['reported_gre']
    full_log = second['task_usage']['tool_log']
    assert any(entry['tool'] == 'check_constraints' and len(entry['result']['data']['reports']) == 83
               for entry in full_log)


def test_valid_formal_recommendation_takes_precedence_over_its_preliminary_duplicate():
    class CrossListedFixture(BroadFixture):
        def generate(self, kind, purpose, payload, session):
            draft = super().generate(kind, purpose, payload, session)
            if purpose == 'rank':
                draft.suggestions = [*draft.suggestions[:2], PreliminaryRecommendationDraft(
                    program_id=draft.recommendations[0].program_id, reason_check_ids=['english'],
                )]
            return draft

    result = run(strategy='plan', provider=CrossListedFixture())
    assert result['validation_passed']
    assert [item['program_id'] for item in result['recommendations']] == ['cmu-msaii-pittsburgh']
    assert len(result['preliminary_recommendations']) >= 2
    assert result['validation_warnings'] == [{
        'program_id': 'cmu-msaii-pittsburgh', 'code': 'PRELIMINARY_DUPLICATE_OF_FORMAL',
    }]


def test_reviewed_scope_uses_only_official_records():
    p,s=load_seed()
    r=start_task(Session(profile=tiering_profile()),request_id=str(uuid4()),programs=p,sources=s,
        settings=replace(load_settings(),enabled=False),as_of=AS_OF,strategy='fixed',provider=FixtureProvider())
    assert r['catalog_program_count']==len(p) and 'preliminary_recommendations' not in r


def test_hot_upgrade_keeps_session_and_provider_classes_in_an_isolated_process():
    code="""
from dataclasses import asdict,replace
from datetime import date
from gradmatch.session import Session,tiering_profile
from gradmatch.providers import OpenAIProvider,INSTRUCTIONS
from gradmatch.catalog import load_seed
from gradmatch.config import load_settings
import gradmatch.service,gradmatch.agent,gradmatch.planning,gradmatch.release as release
session=Session(profile=tiering_profile());session.messages.append({'role':'user','content':'Preserve this fictional conversation'})
before=asdict(session);session_kind=type(session);provider_kind=OpenAIProvider
for name in release._ENGINE_MODULES:
    module=__import__(name,fromlist=[''])
    module.BROAD_ENGINE_VERSION=0
for purpose in ['rank','act','plan']:
    INSTRUCTIONS[purpose]=INSTRUCTIONS[purpose].split(' M6.3 BROAD CONTRACT:')[0]
release._signature=None
release.refresh_catalog_modules()
from gradmatch.providers import OpenAIProvider as after_provider
from gradmatch.service import start_task
assert type(session) is session_kind and asdict(session)==before and after_provider is provider_kind
assert INSTRUCTIONS['rank'].count('M6.3 BROAD CONTRACT:')==1
p,s=load_seed()
r=start_task(session,request_id='isolated-upgrade',programs=p,sources=s,settings=replace(load_settings(),enabled=False,api_key=''),as_of=date(2026,11,21),strategy='react',recommendation_scope='broad')
assert r['catalog_program_count']==83 and r['preliminary_recommendations'] and not session.usage
print('hot-upgrade passed')
"""
    result=subprocess.run([sys.executable,'-c',code],cwd=PROJECT_ROOT,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr


def test_actual_generate_uses_all_83_by_default_and_renders_unreviewed_recommendations(tmp_path,monkeypatch):
    monkeypatch.setenv('GRADMATCH_DB_PATH',str(bootstrap_public_catalog(tmp_path/'public')))
    monkeypatch.setenv('GRADMATCH_PUBLIC_CACHE_DIR',str(tmp_path/'public'))
    monkeypatch.setenv('MODEL_ENABLED','false')
    def deny(*args,**kwargs):raise AssertionError('No paid call in page verification')
    monkeypatch.setattr(OpenAIProvider,'generate',deny)
    app=AppTest.from_file(str(PROJECT_ROOT/'app.py'),default_timeout=30).run()
    app.button(key='m35_load_example').click().run()
    app.button(key='m2_generate').click().run()
    assert not app.exception
    r=app.session_state['m2_session'].current_result
    assert r['recommendation_scope']=='broad' and r['catalog_program_count']==83
    assert any(x['program_id'].startswith('community-') for x in r['preliminary_recommendations'])
    assert any('Recommendation pool: 83 programs' in c.value for c in app.caption)
    shortlist = next(tab for tab in app.tabs if tab.label == "Shortlist")
    card_text = [item.value for item in shortlist.markdown]
    for label in ("**Full-program tuition**", "**Next listed round**", "**Confirm first**"):
        assert sum(text.startswith(label) for text in card_text) == len(r["preliminary_recommendations"])
    assert any(text.startswith("**Full-program tuition**") and "Within budget" in text for text in card_text)
    assert len([item for item in shortlist.expander if item.label == "Details and sources"]) == len(r["preliminary_recommendations"])
    assert not app.session_state['m2_session'].usage
    app.selectbox(key='m63_pool').set_value('Reviewed official records only').run()
    app.button(key='m2_generate').click().run()
    assert not app.exception and app.session_state['m2_session'].current_result['catalog_program_count']==24

    session = app.session_state["m2_session"]
    task = session.agent_task
    task.turns = task.limits["max_turns"]
    app.button(key="m2_generate").click().run()
    assert not app.exception and session.current_result["status"] == "budget_exhausted"
    assert any(item.value == "Partial assessment" for item in app.subheader)
    assert app.button(key="m2_retry").label == "Start new assessment with saved profile"
    app.button(key="m2_retry").click().run()
    assert not app.exception and session.agent_task.task_id != task.task_id
    assert session.profile.tuition_budget_usd == 140000 and not session.usage


@pytest.mark.parametrize("method,decision,restarts_task", [
    ("ReAct agent", "act", False),
    ("Plan-and-replan agent", "plan", True),
])
def test_saved_budget_can_be_retried_after_model_failure(tmp_path, monkeypatch, method, decision, restarts_task):
    monkeypatch.setenv("GRADMATCH_DB_PATH", str(bootstrap_public_catalog(tmp_path / "public")))
    monkeypatch.setenv("GRADMATCH_PUBLIC_CACHE_DIR", str(tmp_path / "public"))
    monkeypatch.setenv("MODEL_ENABLED", "true")
    monkeypatch.setenv("MODEL_API_KEY", "test-key")
    fixture = BroadFixture()
    failed = False

    def generate(_provider, kind, purpose, payload, session):
        nonlocal failed
        reply = fixture.generate(kind, purpose, payload, session)
        if purpose == decision and session.profile.tuition_budget_usd == 50000 and not failed:
            failed = True
            session.usage[-1]["status"] = "error"
            raise ModelUnavailable("Simulated model failure.")
        return reply

    monkeypatch.setattr(OpenAIProvider, "generate", generate)
    app = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=30).run()
    app.selectbox(key="m4_strategy").set_value(method).run()
    app.checkbox(key="m2_allow_model").check().run()
    app.button(key="m35_load_example").click().run()
    app.button(key="m2_generate").click().run()
    assert not app.exception
    session = app.session_state["m2_session"]
    original = session.current_result
    assert any(item["program_id"] == "cmu-msaii-pittsburgh" for item in original["recommendations"])

    app.chat_input(key="m2_chat").set_value("Change my tuition budget to 50000.").run()
    assert not app.exception and failed
    assert app.session_state["m2_last_response"]["status"] == "error"
    assert session.profile.tuition_budget_usd == 50000
    assert session.current_result is None and session.previous_result == original
    assert any("USD 50,000" in caption.value and "Saved profile" in caption.value for caption in app.caption)
    assert any("USD 140,000" in info.value and "Previous assessment" in info.value for info in app.info)
    task_id = session.agent_task.task_id
    usage_before_retry = list(session.usage)
    user_messages = [message for message in session.messages if message["role"] == "user"]
    app.run()
    assert session.usage == usage_before_retry
    expected_label = "Start new assessment with saved profile" if restarts_task else "Retry with saved profile"
    assert app.button(key="m2_retry").label == expected_label

    app.button(key="m2_retry").click().run()
    assert not app.exception
    assert (session.agent_task.task_id != task_id) is restarts_task
    assert session.usage[:len(usage_before_retry)] == usage_before_retry
    assert [message for message in session.messages if message["role"] == "user"] == user_messages
    assert session.current_result["validation_passed"]
    exclusions = {item["program_id"]: item["reason_codes"] for item in session.current_result["excluded"]}
    assert "TUITION_EXCEEDS_BUDGET" in exclusions["cmu-msaii-pittsburgh"]
    assert any("USD 140,000 → USD 50,000" in item.value for item in app.markdown)
    assert any("Removed with a tuition budget failure" in item.value and "MSAII" in item.value for item in app.markdown)
    counts = {metric.label: int(metric.value) for metric in app.metric}
    assert counts["Fails budget check"] >= 1 and counts["Budget fit unverified"] >= 1
    assert not any(button.key == "m2_retry" for button in app.button)


def test_cloud_profile_uses_bundled_dp_and_assigns_every_recommendation_a_tier(tmp_path, monkeypatch):
    public = tmp_path / "public"
    monkeypatch.setenv("GRADMATCH_DB_PATH", str(bootstrap_public_catalog(public)))
    monkeypatch.setenv("GRADMATCH_PUBLIC_CACHE_DIR", str(public))
    monkeypatch.setenv("MODEL_ENABLED", "false")
    monkeypatch.setattr(admission_history, "PREVIEW_FILE", tmp_path / "local-preview-not-present.json")

    app = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=30).run()
    app.button(key="m35_load_example").click().run()
    app.button(key="m2_generate").click().run()
    session = app.session_state["m2_session"]
    original = session.profile.model_dump(mode="json")
    app.chat_input(key="m2_chat").set_value("change the gpa to 3.8").run()
    assert not app.exception
    assert session.profile.model_dump(mode="json") == {
        **original, "profile_version": original["profile_version"] + 1, "gpa": {**original["gpa"], "value": "3.8"},
    }
    assert app.number_input(key="m2_input_gpa").value == 3.8
    assert session.previous_result["profile_version"] == original["profile_version"]
    result = session.current_result
    assert len(result["retrieved_program_ids"]) == 83
    suggestions = result["preliminary_recommendations"]
    assert suggestions and all(item["planning_tier"]["label"] in admission_history.PLANNING_TIERS for item in suggestions)
    by_id = {item["program_id"]: item for item in suggestions}
    msaii = by_id["cmu-msaii-pittsburgh"]
    assert (msaii["opencs_grade"], msaii["planning_tier"]["label"]) == ("S", "Lottery")
    assert result["shortlist_tier_counts"] == dict.fromkeys(admission_history.PLANNING_TIERS, 2)
    assert any("**Target 2**" in line.value and "**Safer 2**" in line.value for line in app.markdown)
    assert all(item["planning_tier"]["history"]["gpa_band"] == "3.75 through 4"
               for item in suggestions if item["planning_tier"]["history"])
    assert any("Matched historical reports" in line.value for line in app.markdown)
    assert any(line.value.startswith("**Next listed round**") and "Official" in line.value
               for line in app.markdown)
    assert any("[OpenCS DataPoints](https://opencs.app/datapoints/)" in line.value for line in app.caption)
    assert any("[OpenCS category S](https://opencs.app/grade/)" in line.value for line in app.caption)
    labels = {tab.label for tab in app.tabs}
    assert {"Study preferences", "Degree and tests", "Preparation", "Shortlist", "Budget and changes", "Checks and sources"} <= labels
    assert {"Optional details", "Advanced settings"} <= {entry.label for entry in app.expander}
    assert "Execution trace" not in labels
    app.checkbox(key="m2_show_trace").check().run()
    assert "Execution trace" in {tab.label for tab in app.tabs}
    app.checkbox(key="m2_show_trace").uncheck().run()

    messages_before = list(session.messages)
    app.button(key="m2_ask_cmu-msaii-pittsburgh").click().run()
    assert not app.exception and session.messages == messages_before and not session.usage
    assert any("**Discussing** Carnegie Mellon University" in item.value for item in app.markdown)
    app.chat_input(key="m2_chat").set_value("What about the deadline?").run()
    assert session.messages[-1]["catalog_program_id"] == "cmu-msaii-pittsburgh"
    assert session.current_result is result and not session.usage
    app.button(key="m2_clear_program_focus").click().run()
    app.chat_input(key="m2_chat").set_value("Does it need GRE?").run()
    assert session.messages[-1]["catalog_program_id"] is None
    assert "Enter the program name" in session.messages[-1]["content"]

    app.chat_input(key="m2_chat").set_value("Change my tuition budget to 50000.").run()
    assert not app.exception
    rows = session.current_result["preliminary_recommendations"]
    assert all(item["program_id"] not in {"nyu-mscs-tandon-brooklyn", "usc-mscs-general-los-angeles"} for item in rows)
    assert all(item["planning_tier"]["label"] in admission_history.PLANNING_TIERS for item in rows)
    assert any(line.value.startswith("**Full-program tuition**") and "Budget fit unverified" in line.value
               for line in app.markdown)
    assert any(line.value == "**Confirm first** Confirm the full-program tuition with the university."
               for line in app.markdown)

    shortlist = session.current_result
    app.chat_input(key="m2_chat").set_value("what's the tuition of University of Washington — MSECE, Seattle").run()
    assert not app.exception and session.current_result is shortlist
    assert any("USD 50,850" in item.value and "USD 1,130" in item.value for item in app.markdown)
    app.chat_input(key="m2_chat").set_value("what about the deadline").run()
    app.chat_input(key="m2_chat").set_value("Does it need GRE?").run()
    assert not app.exception and session.current_result is shortlist
    assert "GRE scores are neither required nor accepted" in session.messages[-1]["content"]
    app.chat_input(key="m2_chat").set_value(
        "what is the tuition of New York University — Master of Science in Computer Science"
    ).run()
    app.chat_input(key="m2_chat").set_value("what about the deadline").run()
    assert not app.exception and session.current_result is shortlist
    answer = session.messages[-1]["content"]
    assert "New York University" in answer and "2026-12-01" in answer and "2027-02-15" in answer
    app.chat_input(key="m2_chat").set_value(
        "what is the tuition of Carnegie Mellon University — MCDS, Pittsburgh"
    ).run()
    app.chat_input(key="m2_chat").set_value("what about the Financial Aid").run()
    assert not app.exception and session.current_result is shortlist
    assert "I can't verify that from the available information." in session.messages[-1]["content"]
    assert not any("Complete the requested applicant fields" in warning.value for warning in app.warning)


def test_catalog_questions_answer_from_evidence_with_paid_react_enabled(monkeypatch):
    def deny_model(*args, **kwargs):
        pytest.fail("A catalog question should use the reviewed evidence directly")

    monkeypatch.setattr(OpenAIProvider, "generate", deny_model)
    session = Session(profile=tiering_profile())
    shortlist = run(session)
    saved_profile = session.profile.model_dump()
    task = session.agent_task
    tools_before = task.tools
    programs, sources = load_seed()
    settings = replace(load_settings(), enabled=True, api_key="sk-test-unused-catalog-question")
    assert settings.ready

    def ask(message):
        return start_task(session, request_id=str(uuid4()), programs=programs, sources=sources,
            settings=settings, as_of=AS_OF, message=message, strategy="react", recommendation_scope="broad")

    reply = ask("what's the tuition of University of Washington — MSECE, Seattle")
    assert reply["program_id"] == "uw-ece-msece-pmp-seattle"
    assert reply["model_calls"] == 0 and reply["status"] == "catalog_answer"
    assert "USD 50,850" in reply["message"] and "45 credits" in reply["message"]
    assert any("program-costs-and-financial-support" in row["url"] for row in reply["citations"])

    deadline = ask("What about its deadline?")
    assert deadline["program_id"] == reply["program_id"]
    assert deadline["topic"] == "deadline" and deadline["model_calls"] == 0
    for prompt in ("Does it need GRE?", "Is the GRE required?", "Do I need to take the GRE?"):
        gre = ask(prompt)
        assert gre["program_id"] == reply["program_id"] and gre["model_calls"] == 0
        assert "GRE scores are neither required nor accepted" in gre["message"]
        assert any("/pmp/admissions/" in row["url"] for row in gre["citations"])
    nyu = ask("what is the tuition of New York University — Master of Science in Computer Science")
    assert nyu["program_id"] == "nyu-mscs-tandon-brooklyn" and "USD 78,780" in nyu["message"]
    # A session may still contain the old routing's generic reply after deployment.
    session.messages.extend([
        {"role": "user", "content": "what about the deadline"},
        {"role": "assistant", "content": "Recommendations selected.", "profile_version": session.profile.profile_version},
    ])
    for prompt in ("what about the deadline", "and the deadline?", "When’s its deadline?", "How about the deadline?"):
        follow_up = ask(prompt)
        assert follow_up["program_id"] == nyu["program_id"] and follow_up["model_calls"] == 0
        assert "2026-12-01" in follow_up["message"] and "2027-02-15" in follow_up["message"]
        assert any("application-deadlines" in row["url"] for row in follow_up["citations"])
    cmu_deadline = ask("When is the application deadline for community-ss-cmu-mscs?")
    assert "2026-12-09" in cmu_deadline["message"] and cmu_deadline["citations"]
    gre = ask("Does Carnegie Mellon University MS, Pittsburgh require the GRE?")
    assert "Which program do you mean?" in gre["message"]
    assert gre["program_id"] is None
    assert ask("and the deadline?")["program_id"] is None
    assert ask("Does it need GRE?")["program_id"] is None
    exact = ask("Do I need to take the GRE for community-ss-cmu-mscs?")
    assert "strongly recommended" in exact["message"] and exact["citations"]
    required = ask("Is a GRE score required for cmu-mcds-pittsburgh?")
    assert "GRE is required" in required["message"] and "at-home test is accepted" in required["message"]
    optional = ask("Does rice-mcs-houston require GRE scores?")
    assert "GRE is optional" in optional["message"] and optional["citations"]
    unverified = ask("Is GRE required for community-sss-mit-cse?")
    assert "does not verify this policy" in unverified["message"] and not unverified["citations"]

    mcds = ask("what is the tuition of Carnegie Mellon University — MCDS, Pittsburgh")
    pending = [{"question_id": "english", "requested_fields": ["english"], "text": "Provide TOEFL details."}]
    session.pending_questions = pending.copy()
    for prompt in ("what about the Financial Aid", "Does it offer assistantships?", "Financial aid", "When are decisions released?"):
        unsupported = ask(prompt)
        assert unsupported["status"] == "catalog_answer" and unsupported["model_calls"] == 0
        assert unsupported["message"] == "I can't verify that from the available information."
        assert "pending_questions" not in unsupported
    assert session.pending_questions == pending
    assert ask("Is GRE required?")["program_id"] == mcds["program_id"] == "cmu-mcds-pittsburgh"

    unknown = ask("What's the tuition of UW-MSCSS-Tacoma?")
    assert "unavailable in the reviewed evidence" in unknown["message"] and not unknown["citations"]
    assert session.current_result is shortlist and session.profile.model_dump() == saved_profile
    assert session.agent_task is task and task.tools == tools_before and not session.usage


def test_planning_tier_requires_stronger_evidence_and_verified_checks_for_safer():
    assert admission_history.planning_tier(None, hard_checks_passed=True)["label"] == "Reach"
    history = {"admitted": 10, "rejected": 2}
    assert admission_history.planning_tier(history, hard_checks_passed=False)["label"] == "Target"
    assert admission_history.planning_tier(history, hard_checks_passed=True)["label"] == "Safer"


def test_opencs_planning_tiers_follow_category_order_and_include_matched_history():
    history = {"admitted": 10, "rejected": 2}
    rows = [admission_history.planning_tier(history, hard_checks_passed=False, opencs_grade=grade)
            for grade in admission_history.OPENCS_PLANNING_TIERS]
    positions = [admission_history.PLANNING_TIERS.index(row["label"]) for row in rows]
    assert positions == sorted(positions)
    assert all(row["basis"] == "opencs_relative" and row["history"] == history for row in rows)


def test_model_drafting_only_lottery_candidates_still_gives_a_balanced_shortlist():
    from gradmatch.broad_catalog import OPENCS_GRADES_FILE

    grades = json.loads(OPENCS_GRADES_FILE.read_text(encoding="utf-8"))["programs"]

    class LotteryFixture(FixtureProvider):
        def generate(self, kind, purpose, payload, session):
            draft = super().generate(kind, purpose, payload, session)
            if purpose == "rank":
                formal = {item.program_id for item in draft.recommendations}
                lottery = [pid for pid in payload["allowed_preliminary_program_ids"]
                           if grades.get(pid) in {"S", "SS", "SSS"} and pid not in formal]
                assert len(lottery) >= 8
                draft.suggestions = [PreliminaryRecommendationDraft(program_id=pid, reason_check_ids=["english"])
                                     for pid in lottery[:8]]
            return draft

    session = Session(profile=tiering_profile())
    provider = LotteryFixture()
    initial = run(session, provider=provider)
    rows = initial["preliminary_recommendations"]
    assert initial["validation_passed"] and initial["shortlist_tier_counts"] == dict.fromkeys(admission_history.PLANNING_TIERS, 2)
    assert all(row["selection_method"] == "tier_coverage" for row in rows if row["planning_tier"]["label"] != "Lottery")
    assert len({row["program_id"] for row in rows + initial["recommendations"]}) == 8

    lowered = run(session, provider=provider, message="Change my tuition budget to 50000.")
    blocked = {row["program_id"] for row in lowered["preliminary_excluded"]}
    assert lowered["validation_passed"] and "cmu-msaii-pittsburgh" in blocked
    assert blocked.isdisjoint(row["program_id"] for row in lowered["preliminary_recommendations"])
