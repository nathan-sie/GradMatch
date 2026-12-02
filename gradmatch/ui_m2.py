"""English applicant workflow; only explicit submissions can invoke the model."""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
import json
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import ValidationError
import streamlit as st

from gradmatch.admission_history import (
    MINIMUM_BAND_REPORTS, OPENCS_DP_SOURCE, OPENCS_DP_URL, OPENCS_GRADE_URL, PLANNING_TIERS,
    load_bundled_preview, load_preview, planning_tier,
)
from gradmatch.catalog import read_catalog
from gradmatch.config import ConfigurationError, load_settings
from gradmatch.constraints import applicable_deadline_rounds, evidence_ids
from gradmatch.schemas import GPA_SCOPE_LABELS, ApplicantProfile
from gradmatch.service import export_session, start_task
from gradmatch.session import Session, synthetic_profile, tiering_profile
from gradmatch.ui_m1 import RULE_NAMES, STATUS, TOPICS, show_table


PRIOR_DEGREE_LABELS = {
    "unknown": "Unknown",
    "none": "None",
    "held_or_expected": "Already hold one or expect to complete one",
}
ASSESSMENT_INTERRUPTED = {"error", "stopped", "budget_exhausted"}
TUITION_LIMIT_CODES = {"TUITION_EXCEEDS_BUDGET", "TUITION_MINIMUM_EXCEEDS_BUDGET"}
TUITION_LABELS = {"pass": "Within budget", "fail": "Fails budget check", "unknown": "Budget fit unverified"}
TIER_COLORS = {"Lottery": "violet", "Reach": "orange", "Target": "blue", "Safer": "green"}


def render_m2(database, *, directory=None):
    programs, sources = read_catalog(database)
    try:
        settings = load_settings()
    except ConfigurationError as error:
        st.error(str(error))
        return
    if "m2_session" not in st.session_state:
        st.session_state["m2_session"] = Session()
    session = st.session_state["m2_session"]
    history_snapshot = load_preview() or load_bundled_preview()
    with st.sidebar:
        st.markdown("**Recommendation mode**")
        allow_model = st.checkbox("AI-assisted ranking (paid)", value=False,
            key="m2_allow_model", disabled=not settings.ready or session.active)
        provider_name = "DeepSeek" if settings.provider == "deepseek" else "OpenAI"
        st.caption(f"Free screening uses catalog rules. AI-assisted ranking sends your profile and submitted messages to {provider_name}."
                   if settings.ready else "Free screening is available. AI-assisted ranking is unavailable for this deployment.")
        with st.expander("Advanced settings", expanded=False) as advanced:
            strategy_label = st.selectbox("Execution method", ["ReAct agent", "Plan-and-replan agent", "Fixed baseline"],
                                          key="m4_strategy", disabled=session.active)
            if st.session_state.get("m4_mode") == "Reviewed snapshots":
                st.session_state["m4_mode"] = "Catalog snapshots"
            mode_label = st.selectbox("Evidence mode", ["Catalog snapshots", "Live official pages"],
                                      key="m4_mode", disabled=session.active)
            pool_label = st.selectbox("Recommendation pool", ["All 83 programs (official + community data)", "Reviewed official records only"],
                                      key="m63_pool", disabled=session.active)
            show_trace = st.checkbox("Show execution trace tab", key="m2_show_trace")
            if st.button("Load synthetic example", key="m2_load_example", disabled=session.active, use_container_width=True):
                session.update(synthetic_profile().model_dump(exclude={"profile_version"}), unknown_fields=set())
                st.session_state.pop("m2_form_version", None)
                st.toast("Synthetic example loaded.")
            if st.button("Start new session", key="m2_reset", disabled=session.active, use_container_width=True):
                st.session_state["m2_session"] = Session()
                for key in list(st.session_state):
                    if key.startswith("m2_input_") or key in {
                        "m2_form_version", "m2_allow_model", "m2_last_response", "m2_program_focus",
                        "m6_show_exploration", "ui_tier_filter",
                    }:
                        del st.session_state[key]
                st.rerun()
    strategy = {"ReAct agent": "react", "Plan-and-replan agent": "plan", "Fixed baseline": "fixed"}[strategy_label]
    data_mode = "live" if mode_label == "Live official pages" else "snapshot"
    recommendation_scope = "broad" if pool_label.startswith("All 83") else "reviewed"
    active_settings = replace(settings, enabled=settings.enabled and allow_model)
    focus = st.session_state.get("m2_program_focus")
    if focus and recommendation_scope == "reviewed" and all(p.program_id != focus[0] for p in programs):
        st.session_state.pop("m2_program_focus", None)
    # Restore form widgets from the authoritative profile after chat or sample updates.
    if (st.session_state.get("m2_form_version") != session.profile.profile_version
            or "m2_input_gpa" not in st.session_state):
        sync_profile_inputs(session.profile)
        st.session_state["m2_form_version"] = session.profile.profile_version

    generate = False
    with st.container(border=True):
        info_col, btn_col1, btn_col2 = st.columns([2.4, 1, 1.1], vertical_alignment="center")
        with info_col:
            st.markdown("**Applicant profile**")
            gpa_summary = (f"{session.profile.gpa.value} / {session.profile.gpa.scale} ({session.profile.gpa.scope.replace('_', ' ')})"
                if session.profile.gpa else "Unknown")
            intake_summary = (f"{session.profile.intake.term.title()} {session.profile.intake.year}"
                if session.profile.intake else "Intake unknown")
            goal_summary = session.profile.goal.title() if session.profile.goal else "Goal unknown"
            if session.profile.profile_version > 1:
                st.caption(f"GPA: {gpa_summary} · {session.profile.major or 'Major unknown'} · "
                           f"Tuition budget: {format_usd(session.profile.tuition_budget_usd)} · "
                           f"{intake_summary} · {goal_summary}")
            else:
                st.caption("Fill in your details below and select Save and generate, or try a sample profile.")
            st.caption("AI-assisted ranking enabled." if allow_model else "Free screening")
        if btn_col1.button("Try a sample profile", key="m35_load_example", disabled=session.active, use_container_width=True):
            session.update(tiering_profile().model_dump(exclude={"profile_version"}), unknown_fields=set())
            st.session_state.pop("m2_form_version", None)
            st.toast("Sample profile loaded. Click 'Generate from saved profile' to run.")
            st.rerun()
        if session.profile.profile_version > 1:
            generate = btn_col2.button(
                "Generate from saved profile", key="m2_generate", disabled=session.active,
                help="Uses the saved details shown here. To apply form edits, select Save and generate below.",
                use_container_width=True,
            )
    with st.expander("Applicant information", expanded=session.current_result is None):
        form = profile_form(session.profile)

    def run(**kwargs):
        focus = st.session_state.get("m2_program_focus")
        with st.spinner("Checking the current profile and evidence..."):
            response = start_task(session, request_id=str(uuid4()), programs=programs, sources=sources,
                settings=active_settings, as_of=datetime.now(ZoneInfo("America/Los_Angeles")).date(),
                strategy=strategy, data_mode=data_mode, recommendation_scope=recommendation_scope,
                history_preview=history_snapshot, catalog_focus=focus[0] if focus else None, **kwargs)
        if response.get("status") == "catalog_answer" and response.get("topic"):
            if response["program_id"]:
                st.session_state["m2_program_focus"] = (response["program_id"], response["program_label"])
            else:
                st.session_state.pop("m2_program_focus", None)
        st.session_state["m2_last_response"] = response
        st.rerun()

    if form:
        changes, unknown, action = form
        if action == 'explore':
            session.update(changes, unknown_fields=unknown)
            st.session_state['m6_show_exploration'] = True
            st.rerun()
        else:
            run(changes=changes, unknown_fields=unknown)
    if generate:
        run()

    latest = st.session_state.get("m2_last_response")
    interrupted = (latest and latest.get("profile_version") == session.profile.profile_version
                   and latest.get("status") in ASSESSMENT_INTERRUPTED)
    result = session.current_result
    has_current_result = bool(result and result["profile_version"] == session.profile.profile_version)

    main_col, chat_col = st.columns([1.65, 1], gap="large")

    with main_col:
        if interrupted:
            if latest["status"] == "budget_exhausted":
                st.warning("The assessment stopped at an execution limit. Any validated checks from this run are shown as a partial assessment.")
            else:
                st.warning(latest["message"])
            st.caption(f"Saved profile v{session.profile.profile_version} · Tuition budget {format_usd(session.profile.tuition_budget_usd)}")
            if latest.get("retrieved_program_ids"):
                count = len(latest["retrieved_program_ids"])
                st.caption(f"Checked {count} programs for this saved profile. See Checks and sources for findings.")
            usage = latest["task_usage"]
            plan = usage.get("plan") or {}
            revisions = plan.get("revisions", [])
            needs_new_task = bool(usage["stop_reason"] not in {None, "finished"}
                                  or (revisions and revisions[-1]["status"] == "stopped"))
            session_limit = active_settings.ready and len(session.usage) >= active_settings.limits["max_model_calls_per_session"]
            if session_limit:
                st.info("The session model-call limit has been reached. Turn off model calls to run deterministic checks.")
            retry_label = "Start new assessment with saved profile" if needs_new_task else "Retry with saved profile"
            if st.button(retry_label, key="m2_retry", disabled=session.active or session_limit):
                run(new_task=needs_new_task)
        if latest and latest.get("status") == "needs_input" and latest.get("profile_version") == session.profile.profile_version:
            st.warning(latest.get("message", "More information is needed."))
            for question in latest.get("pending_questions", []):
                st.write(question["text"])
        if has_current_result:
            task = session.agent_task
            if task and result.get("task_id") == task.task_id:
                evidence_programs, evidence_sources = task.programs, task.sources
            else:
                evidence_programs, evidence_sources = programs, sources
            history = history_snapshot.compare(session.profile) if history_snapshot else None
            render_result(result, evidence_programs, evidence_sources, history=history, previous=session.previous_result,
                          earlier_run=bool(interrupted and result.get("run_id") != latest["run_id"]),
                          session=session, settings=settings, latest=latest, show_trace=show_trace)
        elif session.previous_result:
            previous = session.previous_result
            previous_budget = previous.get("profile_summary", {}).get("tuition_budget_usd")
            st.info(f"Previous assessment used profile v{previous['profile_version']} with a tuition budget of "
                    f"{format_usd(previous_budget)}. Generate an assessment for the saved profile to see updated results.")
        elif not interrupted and not (latest and latest.get("status") == "needs_input"):
            st.info("Click **Try a sample profile** and **Generate from saved profile** above to screen all 83 programs.")
        if directory:
            from gradmatch.ui_directory import render_exploration
            with st.expander("Browse candidates", expanded=bool(st.session_state.get("m6_show_exploration"))):
                render_exploration(directory, session.profile, programs, sources)

    with chat_col:
        with st.container(border=True):
            st.subheader("Conversation", anchor="conversation")
            if focus := st.session_state.get("m2_program_focus"):
                st.markdown(f"**Discussing** {focus[1]}")
                if st.button("Clear program", key="m2_clear_program_focus", disabled=session.active):
                    st.session_state.pop("m2_program_focus", None)
                    st.rerun()
                st.caption("Try “What about the deadline?” or “Is GRE required?”")
            else:
                st.caption("Select Ask about this program on a recommendation, or type a program name in your question.")
            with st.container(height=420, border=False):
                if session.messages:
                    for msg in session.messages:
                        with st.chat_message(msg["role"]):
                            st.write(msg["content"])
                else:
                    with st.chat_message("assistant"):
                        st.write("Ask about tuition, deadlines or GRE. You can also say “Change my tuition budget to 50000.”")

    with advanced:
        render_session_details(session, settings, latest, result)

    if message := st.chat_input("Ask a question or update your profile", key="m2_chat", disabled=session.active):
        run(message=message)


def render_session_details(session, settings, latest, result):
    with st.expander("Session and execution details"):
        st.caption(f"Model {settings.model} · Model requests in this session: {len(session.usage)}")
        if result:
            st.caption(f"Result method {result['strategy']} · Evidence mode {result['data_mode']}")
            if result.get("evidence_notice"):
                st.caption(result["evidence_notice"])
        if task := session.agent_task:
            st.caption(f"Tools {task.tools}/{task.limits['max_tools']} · Model calls {task.models}/{task.limits['max_models']} "
                       f"· Page requests {task.pages}/{task.limits['max_pages']} · User turns {task.turns}/{task.limits['max_turns']}")
            if st.button("Start new task (keep profile)", key="m4_new_task", disabled=session.active, use_container_width=True):
                session.agent_task = None
                st.info("The next submission starts a fresh task. Your profile and session model limit are retained.")
        if latest:
            st.caption(f"Status: {latest['status']} · Model: {latest['model_status']} · Model calls: {latest['model_calls']} · Service time: {latest['service_latency_ms']:,.0f} ms")
        st.caption("Enable Show execution trace tab to see plan revisions, tool calls, and token usage beside the shortlist.")
        st.download_button("Download current session JSON", json.dumps(export_session(session), ensure_ascii=False, indent=2),
            file_name="gradmatch_m2_session.json", mime="application/json", key="m2_export", use_container_width=True)
        st.caption("The download includes the profile and messages from this browser session.")


def render_execution_trace(session, settings, latest, result):
    st.write("**Execution summary**")
    if result:
        st.caption(f"Method: {result['strategy']} · Evidence mode: {result['data_mode']} · Model: {settings.model}")
        if result.get("evidence_notice"):
            st.caption(result["evidence_notice"])
    if task := session.agent_task:
        c1, c2, c3, c4 = st.columns(4)
        c1.markdown(f"**Tool calls**  \n{task.tools} / {task.limits['max_tools']}")
        c2.markdown(f"**Model calls**  \n{task.models} / {task.limits['max_models']}")
        c3.markdown(f"**Page reads**  \n{task.pages} / {task.limits['max_pages']}")
        c4.markdown(f"**User turns**  \n{task.turns} / {task.limits['max_turns']}")
        if task.plan_state:
            plan = task.plan_state.public()
            st.write("**Execution plan**")
            st.caption(f"Replans: {plan['replans']}/{task.limits['max_replans']}")
            if plan["revisions"]:
                revision = plan["revisions"][-1]
                st.write(revision["summary"])
                st.caption(f"Revision {revision['revision']} · {revision['reason_code']} · {revision['status']}")
                show_table([{"Step": step["step_id"], "Action": step["tool"], "Status": step["status"]}
                            for step in revision["steps"]])
            validation_failures = [
                {"Revision": revision["revision"], "Attempt": step.get("validation_attempt"),
                 "Program ID": finding.get("program_id", "—"),
                 "Validation error": finding.get("code") or ", ".join(finding.get("codes", []))}
                for revision in plan["revisions"] for step in revision["steps"]
                for finding in step.get("validation_errors", [])
            ]
            if validation_failures:
                with st.expander("Ranking validation failures"):
                    show_table(validation_failures)
            with st.expander("Full plan history JSON", expanded=False):
                st.json(plan)
        tool_log = (latest or {}).get("task_usage", {}).get("tool_log") or getattr(task, "tool_log", None) or []
        if tool_log:
            st.write("**Tool calls in this task**")
            show_table([{
                "#": idx + 1,
                "Tool": entry.get("tool", "—"),
                "Profile v": entry.get("profile_version", "—"),
                "OK": "Yes" if entry.get("result", {}).get("ok", True) else "No",
            } for idx, entry in enumerate(tool_log[-12:])])
    if session.usage:
        st.write("**Model usage in this session**")
        show_table([{"Purpose": u["purpose"], "Status": u["status"], "Input tokens": u["input_tokens"],
            "Output tokens": u["output_tokens"], "Cached input": u["cached_input_tokens"],
            "Elapsed ms": u["duration_ms"], "Est. USD": u["estimated_cost_usd"] or "Unknown"} for u in session.usage])
    if latest:
        st.caption(f"Latest status: {latest['status']} · Model status: {latest['model_status']} · Service time: {latest['service_latency_ms']:,.0f} ms")
        with st.expander("Raw run metadata", expanded=False):
            st.json({key: latest.get(key) for key in ["request_id", "run_id", "profile_version", "validation_errors", "model_config"]})


def sync_profile_inputs(profile):
    """Send authoritative values to existing keyed browser widgets.

    Deleting a key and changing its default does not update an existing
    Streamlit 1.67 browser widget. Explicit assignments also preserve the
    paid-call checkbox, which is outside this form.
    """
    english, degree, gre = profile.english, profile.degree, profile.gre
    values = {
        "gpa": float(profile.gpa.value) if profile.gpa else None,
        "scale": float(profile.gpa.scale) if profile.gpa else 4.0,
        "scope": profile.gpa.scope if profile.gpa else "overall",
        "institution": profile.institution or "", "country": profile.institution_country or "",
        "major": profile.major or "", "goal": profile.goal,
        "degree_completion": degree.completion if degree else "unknown",
        "degree_recognition": degree.recognition if degree else "unknown",
        "degree_field": degree.field if degree else "unknown",
        "degree_country": (degree.country or "") if degree else "",
        "degree_prior_academic_graduate_degree": getattr(degree, "prior_academic_graduate_degree", "unknown"),
        "budget": str(profile.tuition_budget_usd) if profile.tuition_budget_usd is not None else "",
        "basis": profile.budget_basis,
        "year": profile.intake.year if profile.intake else None,
        "term": profile.intake.term if profile.intake else None,
        "category": profile.applicant_category, "mode": profile.study_mode,
        "english_version": english.version if english else profile.english_status,
        "english_total": float(english.total) if english else 0.0,
        "has_date": bool(english and english.test_date), "test_date": english.test_date if english else None,
        "has_gre": gre is not None,
        "gre_verbal": gre.verbal if gre else 130,
        "gre_quantitative": gre.quantitative if gre else 130,
        "gre_writing": float(gre.writing) if gre else 0.0,
        "gre_date": gre.test_date if gre else None,
        "gre_format": gre.format if gre else "unknown",
        "courses": [name for name, complete in profile.coursework.items() if complete is True and name in TOPICS],
        "absent_courses": [name for name, complete in profile.coursework.items() if complete is False and name in TOPICS],
    }
    for name in ["reading", "listening", "speaking", "writing"]:
        values[name] = str(english.subscores.get(name, "")) if english else ""
    for field in ["research", "work_experience"]:
        values[field + "_known"] = getattr(profile, field) is not None
        values[field] = "\n".join(getattr(profile, field) or [])
    st.session_state.update({"m2_input_" + name: value for name, value in values.items()})


def profile_form(profile):
    def key(name): return "m2_input_" + name
    with st.form("m2_profile_form"):
        st.caption("Leave GPA, tuition budget, or both intake fields blank if you don't know them yet.")
        c1, c2 = st.columns(2)
        major = c1.text_input("Undergraduate major (blank means unknown)", value=profile.major or "", key=key("major"))
        goals = [None, "employment", "research", "mixed"]
        goal = c2.selectbox("Main goal", goals, index=goals.index(profile.goal),
            format_func=lambda value: value.title() if value else "Unknown", key=key("goal"))
        g1, g2, g3 = st.columns([1, 1, 1.4])
        gpa = g1.number_input("GPA (original scale)", min_value=0.0,
            value=None, placeholder="e.g. 3.8", key=key("gpa"))
        scale = g2.number_input("GPA scale maximum", min_value=0.1,
            value=float(profile.gpa.scale) if profile.gpa else 4.0, key=key("scale"))
        scopes = list(GPA_SCOPE_LABELS)
        scope = g3.selectbox("GPA calculation scope", scopes, index=scopes.index(profile.gpa.scope) if profile.gpa else 0,
            format_func=GPA_SCOPE_LABELS.__getitem__, key=key("scope"))
        gpa_error = st.empty()
        budget = st.text_input("Full-program tuition budget (USD, excluding living costs)",
            value=str(profile.tuition_budget_usd) if profile.tuition_budget_usd is not None else "", key=key("budget"),
            placeholder="e.g. 70,000", help="Enter an amount such as 70000, 70,000, or $70,000.50.")
        budget_error = st.empty()
        i1, i2 = st.columns(2)
        year = i1.number_input("Intake year", min_value=2020, max_value=2100,
            value=None, placeholder="e.g. 2027", key=key("year"))
        terms = ["fall", "spring", "summer", "winter"]
        term = i2.selectbox("Intake term", terms, index=None,
            placeholder="Choose a term", format_func=str.title, key=key("term"))
        intake_error = st.empty()
        with st.expander("Optional details", expanded=False):
            st.caption("Add these when you know them to check more program requirements.")
            preferences, tests, preparation = st.tabs(["Study preferences", "Degree and tests", "Preparation"])
            with preferences:
                bases = ["published_rate_estimate", "guaranteed_final"]
                basis = st.selectbox("Budget basis", bases, index=bases.index(profile.budget_basis),
                    format_func=lambda value: "Published-rate estimate; future increases not guaranteed" if value == "published_rate_estimate" else "Require a guaranteed final tuition price", key=key("basis"))
                categories = ["international", "domestic"]
                category = st.selectbox("Applicant category", categories, index=categories.index(profile.applicant_category),
                    format_func=lambda value: "International applicant" if value == "international" else "U.S. domestic applicant", key=key("category"))
                modes = ["full_time", "part_time"]
                mode = st.selectbox("Study mode", modes, index=modes.index(profile.study_mode),
                    format_func=lambda value: "Full-time" if value == "full_time" else "Part-time", key=key("mode"))
            with tests:
                institution = st.text_input("Undergraduate institution (optional)", value=profile.institution or "", key=key("institution"))
                country = st.text_input("Institution country (optional)", value=profile.institution_country or "", key=key("country"))
                st.write("**Degree background**")
                degree = profile.degree
                degree_values = {}
                for field, label, options in [
                    ("completion", "Degree completion", ["unknown", "completed", "expected_before_enrollment", "not_before_enrollment"]),
                    ("recognition", "Credential status (self-reported)", ["unknown", "recognized_bachelors_or_equivalent", "not_recognized"]),
                    ("field", "Degree field", ["unknown", "CS", "ECE", "STEM", "other"])]:
                    selected = getattr(degree, field) if degree else "unknown"
                    degree_values[field] = st.selectbox(label, options, index=options.index(selected),
                        format_func=lambda v: v.replace("_", " ").capitalize() if v not in {"CS", "ECE", "STEM"} else v, key=key("degree_"+field))
                degree_values["country"] = st.text_input("Degree country (ISO code, e.g. US; blank means unknown)",
                    value=degree.country or "" if degree else "", key=key("degree_country")).strip().upper() or None
                previous = getattr(degree, "prior_academic_graduate_degree", "unknown")
                degree_values["prior_academic_graduate_degree"] = st.selectbox("Previous academic graduate degree",
                    list(PRIOR_DEGREE_LABELS), index=list(PRIOR_DEGREE_LABELS).index(previous),
                    format_func=PRIOR_DEGREE_LABELS.__getitem__, key=key("degree_prior_academic_graduate_degree"),
                    help="Include an academic master's or doctoral degree already held or expected before enrollment. Professional degrees are excluded from this check.")
                st.caption("The university makes the final credential-equivalency decision. Application document preparation is listed separately.")
                versions = ["unknown", "not_taken", "toefl_120", "toefl_6", "ielts_9", "det_160"]
                labels = ["Unknown", "Not taken yet", "TOEFL legacy (120-point scale)", "TOEFL new (6-point scale)", "IELTS Academic (9-point scale)", "Duolingo English Test (160-point scale)"]
                version = st.selectbox("English test / status", versions,
                    index=versions.index(profile.english.version if profile.english else profile.english_status),
                    format_func=lambda value: labels[versions.index(value)], key=key("english_version"))
                total = st.number_input("English overall score (selected test's original scale)", min_value=0.0,
                    value=float(profile.english.total) if profile.english else 0.0, step=0.5, key=key("english_total"))
                has_date = st.checkbox("English test date is known", value=bool(profile.english and profile.english.test_date), key=key("has_date"))
                test_date = st.date_input("English test date", value=profile.english.test_date if profile.english else None,
                    min_value=date(2000, 1, 1), max_value=date(2100, 12, 31), key=key("test_date"))
                st.caption("Fill only subscores you know. Blank means unknown; use the selected test's original scale.")
                subscores = {}
                for name in ["reading", "listening", "speaking", "writing"]:
                    raw = st.text_input(f"English {name} subscore", value=str(profile.english.subscores.get(name, "")) if profile.english else "", key=key(name))
                    if raw.strip(): subscores[name] = raw.strip()
                st.write("**GRE (needed only by some programs)**")
                has_gre = st.checkbox("GRE result is known", value=profile.gre is not None, key=key("has_gre"))
                gre_values = {}
                for field, label, minimum, maximum, default in [("verbal", "GRE Verbal",130,170,130), ("quantitative", "GRE Quantitative",130,170,130)]:
                    gre_values[field] = st.number_input(label, min_value=minimum, max_value=maximum,
                        value=getattr(profile.gre,field) if profile.gre else default, key=key("gre_"+field))
                gre_values["writing"] = str(st.number_input("GRE Analytical Writing", min_value=0.0,max_value=6.0,step=0.5,
                    value=float(profile.gre.writing) if profile.gre else 0.0,key=key("gre_writing")))
                gre_values["test_date"] = st.date_input("GRE test date (leave blank if unknown)", value=profile.gre.test_date if profile.gre else None,
                    min_value=date(2000,1,1),max_value=date(2100,12,31),key=key("gre_date"))
                formats=["unknown","in_person","at_home"]
                gre_values["format"] = st.selectbox("GRE test format",formats,index=formats.index(profile.gre.format) if profile.gre else 0,
                    format_func=lambda v:v.replace("_"," ").title(),key=key("gre_format"))
            with preparation:
                st.caption("Only confirmed completed courses are marked present. Unselected topics remain unknown.")
                courses = st.multiselect("Completed coursework / demonstrated skills", list(TOPICS),
                    default=[name for name, complete in profile.coursework.items() if complete and name in TOPICS], format_func=TOPICS.get, key=key("courses"))
                absent = st.multiselect("Explicitly missing coursework", list(TOPICS),
                    default=[name for name, complete in profile.coursework.items() if complete is False and name in TOPICS], format_func=TOPICS.get, key=key("absent_courses"))
                experiences = {}
                for field, label in [("research", "Research experience"), ("work_experience", "Work / internship experience")]:
                    known = st.checkbox(label + " is known", value=getattr(profile, field) is not None, key=key(field + "_known"))
                    text = st.text_area(label + " (one item per line; blank with Known checked means none)", value="\n".join(getattr(profile, field) or []), key=key(field))
                    experiences[field] = [line.strip() for line in text.splitlines() if line.strip()] if known else None
        submit, preview = st.columns(2)
        submitted = submit.form_submit_button("Save and generate", key="m2_save_profile", type="primary")
        explore = preview.form_submit_button("Save and preview programs", key="m6_save_exploration")
    if not (submitted or explore):
        return None
    if set(courses) & set(absent):
        st.error("A course cannot be both completed and explicitly missing.")
        return None
    if (year is None) != (term is None):
        intake_error.error("Enter both the intake year and term, or leave both blank.")
        return None
    amount = budget.strip().removeprefix("$").strip()
    budget_message = "Enter a nonnegative tuition budget such as 70000 or $70,000.50, or leave it blank."
    invalid_grouping = "," in amount and not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", amount)
    if (budget.strip() and not amount) or invalid_grouping:
        budget_error.error(budget_message)
        return None
    changes = {"gpa": {"value": str(gpa), "scale": str(scale), "scope": scope} if gpa is not None else None,
        "institution": institution.strip() or None, "institution_country": country.strip() or None,
        "major": major.strip() or None, "goal": goal, "degree": degree_values,
        "gre": gre_values if has_gre else None,
        "tuition_budget_usd": amount.replace(",", "") if amount else None, "budget_basis": basis,
        "intake": {"year": year, "term": term} if year is not None else None,
        "applicant_category": category, "study_mode": mode,
        "english_status": version if version in {"unknown", "not_taken"} else "known",
        "english": None if version in {"unknown", "not_taken"} else {"version": version, "total": str(total),
            "test_date": test_date if has_date else None, "subscores": subscores},
        "coursework": {**dict.fromkeys(courses, True), **dict.fromkeys(absent, False)}, **experiences}
    try:
        ApplicantProfile.model_validate(changes)
    except ValidationError as error:
        fields = {item["loc"][0] for item in error.errors() if item["loc"]}
        if "tuition_budget_usd" in fields:
            budget_error.error(budget_message)
        if "gpa" in fields:
            gpa_error.error("Enter a GPA between zero and the maximum of your original scale.")
        if fields - {"tuition_budget_usd", "gpa"} or not fields:
            st.error("Check the degree and test scores against the selected formats, then submit again.")
        return None
    unknown = {field for field in ["gpa", "major", "goal", "tuition_budget_usd", "intake"] if changes[field] is None}
    if version in {"unknown", "not_taken"}: unknown.add("english")
    if not has_date: unknown.add("english.test_date")
    if degree_values["completion"] == "unknown" or degree_values["recognition"] == "unknown": unknown.add("degree")
    if not has_gre or not gre_values["test_date"]: unknown.add("gre")
    unknown |= {"english.subscores." + name for name in ["reading", "listening", "speaking", "writing"] if name not in subscores}
    return changes, unknown, 'explore' if explore else 'generate'


def format_usd(value):
    if value is None:
        return "Unknown"
    amount = Decimal(value)
    return f"USD {amount:,.0f}" if amount == amount.to_integral_value() else f"USD {amount:,.2f}"


def format_tuition(tuition):
    lower, upper = tuition["lower_usd"], tuition["upper_usd"]
    if lower is None and upper is not None:
        return f"Ceiling {format_usd(upper)}"
    if lower is not None and upper is None:
        return f"Known minimum {format_usd(lower)}"
    if lower != upper:
        return f"Estimated range {format_usd(lower)}–{format_usd(upper)}"
    return format_usd(upper)


def render_tuition_summary(result, names, previous):
    """Summarize the existing tuition checks without re-evaluating a candidate."""
    groups = {status: {} for status in TUITION_LABELS}
    for field, report_key in (("recommendations", "checks"), ("pending_verification", "report")):
        for item in result[field]:
            report = item[report_key]
            check = next(c for c in report["checks"] if c["rule_id"] == "tuition")
            groups[check["status"]][item["program_id"]] = (format_tuition(report["tuition"]), check["explanation"])
    for item in result["excluded"]:
        for code, reason in zip(item["reason_codes"], item["reasons"]):
            if code in TUITION_LIMIT_CODES:
                groups["fail"][item["program_id"]] = ("See budget finding", reason)

    st.write("**Tuition budget check**")
    budget = result.get("profile_summary", {}).get("tuition_budget_usd")
    delta = result["changes_from_previous"]
    if previous and previous["profile_version"] == delta.get("previous_profile_version"):
        old_budget = previous.get("profile_summary", {}).get("tuition_budget_usd")
    else:
        old_budget = budget
    budget_changed = (Decimal(old_budget) if old_budget is not None else None) != (
        Decimal(budget) if budget is not None else None)
    if budget_changed:
        st.write(f"Full-program tuition budget updated: {format_usd(old_budget)} → {format_usd(budget)}")
    else:
        st.write(f"Full-program tuition budget: {format_usd(budget)}")
    for column, (status, label) in zip(st.columns(3), TUITION_LABELS.items()):
        column.metric(label, len(groups[status]))
    st.caption("Counts cover candidates under consideration and exclusions with a tuition finding. Estimates use published rates and exclude living costs. Mandatory fees may be separate or unknown.")
    if budget_changed:
        for item in delta["removed"]:
            pid = item["program_id"]
            if pid in groups["fail"]:
                st.write(f"Removed with a tuition budget failure: {names[pid]}")
    with st.expander("Tuition checks by program"):
        show_table([{"Program": names[pid], "Budget status": TUITION_LABELS[status],
                     "Full-program tuition": amount, "Finding": reason}
                    for status, programs in groups.items()
                    for pid, (amount, reason) in programs.items()])


def render_result(result, programs, sources, *, history=None, previous=None, earlier_run=False,
                  session=None, settings=None, latest=None, show_trace=False):
    names = {p.program_id: f"{p.university} — {p.degree}, {p.campus}" for p in programs}
    for field in ['recommendations', 'preliminary_recommendations', 'pending_verification', 'excluded', 'preliminary_excluded']:
        for item in result.get(field, []):
            identity=item.get('identity',{})
            names.setdefault(item['program_id'], identity.get('university','') + ' — ' + identity.get('program_name',item['program_id']))
    if result["status"] in {"budget_exhausted", "stopped"}:
        st.subheader("Partial assessment")
    elif earlier_run:
        st.subheader("Last completed assessment for this profile")
    else:
        st.subheader("Your recommendations")
    if result.get("ranking_method") == "rule_based_fallback":
        st.info(result["message"])
    elif result["model_status"] == "not_configured" and result.get("message"):
        st.caption("Results use rule-based screening.")
    if result["status"] == "infeasible":
        st.warning("Every program in this catalog has a verified hard failure under your current conditions. This conclusion applies only to this catalog.")
    elif result["status"] == "insufficient_evidence" and result.get('recommendation_scope') != 'broad':
        st.warning("The evidence does not support a complete tiered shortlist. Unknown requirements are not passes, and pending candidates are not recommendations.")
    broad = result.get("recommendation_scope") == "broad"
    if broad:
        st.caption(f"Recommendation pool: {result['recommendation_catalog_count']} programs · "
                   f"Programs screened: {len(result['retrieved_program_ids'])}")
    labels = ["Shortlist", "Budget and changes", "Checks and sources"]
    if show_trace:
        labels.append("Execution trace")
    tabs = st.tabs(labels)
    shortlist, budget, evidence = tabs[:3]
    with shortlist:
        render_profile_gaps(result)
        selected_tier = render_shortlist_overview(result, names, previous=previous)
        if broad:
            render_broad_recommendations(result, history=history, selected_tier=selected_tier)
        render_formal_recommendations(result, programs, names, sources, history, selected_tier=selected_tier)
    with budget:
        render_tuition_summary(result, names, previous)
        if result["changes_from_previous"].get("previous_profile_version") is not None:
            delta = result["changes_from_previous"]
            with st.expander("Changes from the previous assessment", expanded=True):
                st.write("Added:", "; ".join(names.get(pid, pid) for pid in delta["added"]) or "None")
                st.write("Retained:", "; ".join(names.get(pid, pid) for pid in delta["retained"]) or "None")
                for item in delta["removed"]:
                    st.write("Removed: " + names.get(item["program_id"], item["program_id"]))
                    for reason in item["reasons"]: st.caption(reason)
    with evidence:
        if history and history.snapshot.gpa_bands:
            render_history_coverage(history, result, names)
        render_verification(result, names, sources, history, broad)
    if show_trace and session is not None and settings is not None:
        with tabs[3]:
            render_execution_trace(session, settings, latest, result)


def render_profile_gaps(result):
    """Show applicant details that blocked a reviewed check on the shortlist."""
    actions = {
        "MISSING_ENGLISH": "Add your English test and score",
        "MISSING_ENGLISH_SUBSCORES": "Add your English test section scores",
        "MISSING_ENGLISH_TEST_DATE": "Add your English test date",
        "MISSING_REQUIRED_GRE": "Add your GRE scores, date and format",
        "MISSING_DEGREE_BACKGROUND": "Add your degree completion and credential details",
        "MISSING_DEGREE_FIELD": "Add your degree field",
        "COURSEWORK_NOT_PROVIDED": "Add your completed coursework",
    }
    shortlist_ids = {item["program_id"] for item in result.get("preliminary_recommendations", [])}
    by_action = {}
    for candidate in result["pending_verification"]:
        program_id = candidate["program_id"]
        if shortlist_ids and program_id not in shortlist_ids:
            continue
        for check in candidate["report"]["checks"]:
            action = actions.get(check["reason_code"])
            if action and check["status"] == "unknown" and check["source_ids"]:
                by_action.setdefault(action, set()).add(program_id)
    if by_action:
        with st.expander("Details that could improve your checks", expanded=True):
            scope = "shortlisted" if shortlist_ids else "pending"
            for action, ids in sorted(by_action.items(), key=lambda row: (-len(row[1]), row[0])):
                count = len(ids)
                st.write(f"{action} to check {count} {scope} {'program' if count == 1 else 'programs'}.")
            st.caption("Open Applicant information → Optional details, then select Save and generate.")


def suggested_tier(item):
    return item.get("planning_tier") or planning_tier(None, hard_checks_passed=False)


def render_shortlist_overview(result, names, *, previous=None):
    delta = result.get("changes_from_previous") or {}
    if delta.get("previous_profile_version") is not None:
        parts = []
        cur_budget = result.get("profile_summary", {}).get("tuition_budget_usd")
        if previous and previous["profile_version"] == delta.get("previous_profile_version"):
            old_budget = previous.get("profile_summary", {}).get("tuition_budget_usd")
            if (Decimal(old_budget) if old_budget is not None else None) != (Decimal(cur_budget) if cur_budget is not None else None):
                parts.append(f"Budget updated: {format_usd(old_budget)} → {format_usd(cur_budget)}")
        removed_names = [names.get(item["program_id"], item["program_id"]) for item in delta.get("removed", [])]
        added_names = [names.get(pid, pid) for pid in delta.get("added", [])]
        if removed_names:
            parts.append("Removed: " + ", ".join(removed_names[:3]) + (f" (+{len(removed_names) - 3} more)" if len(removed_names) > 3 else ""))
        if added_names:
            parts.append("Added: " + ", ".join(added_names[:3]) + (f" (+{len(added_names) - 3} more)" if len(added_names) > 3 else ""))
        if parts:
            st.info(" · ".join(parts))
    if counts := result.get("shortlist_tier_counts"):
        st.markdown(" · ".join(f"**{tier} {counts[tier]}**" for tier in PLANNING_TIERS))
        empty = [tier for tier in PLANNING_TIERS if counts[tier] == 0]
        if empty:
            st.caption("No eligible planning or formal matches in " + ", ".join(empty)
                       + " after screening for this profile. See Checks and sources for exclusions and evidence gaps.")
    selected_tier = st.segmented_control(
        "Filter by tier",
        ["All", *PLANNING_TIERS],
        default="All",
        key="ui_tier_filter",
        label_visibility="collapsed",
    ) or "All"
    matches = [item for item in result["recommendations"] if selected_tier in {"All", item["tier"]}]
    matches += [item for item in result.get("preliminary_recommendations", [])
                if selected_tier in {"All", suggested_tier(item)["label"]}]
    if matches:
        st.caption("Safer indicates lower relative competition. Tuition uses published rates and excludes living expenses.")
        if any(item.get("opencs_grade") for item in matches):
            st.caption(f"[OpenCS categories]({OPENCS_GRADE_URL}) reflect community judgments about "
                       "competitiveness for applicants with undergraduate degrees from mainland China.")
    elif selected_tier != "All":
        st.info(f"No matches in the {selected_tier} tier for this profile.")
    else:
        st.info("No recommendations for this profile. Open Checks and sources to see what needs verification.")
    return selected_tier


def render_recommendation_summary(program_id, name, tier, *, formal, tuition, budget_status, upcoming, next_step):
    st.markdown(f"**{name}**")
    with st.container(horizontal=True, gap="small"):
        st.badge(tier, color=TIER_COLORS.get(tier, "gray"))
        st.badge("Formal match" if formal else "Planning match", color="green" if formal else "gray")
    amount = format_tuition(tuition) if tuition else "Unknown"
    st.markdown(f"**Full-program tuition** {amount} · **{TUITION_LABELS.get(budget_status, TUITION_LABELS['unknown'])}**")
    if upcoming:
        basis = "Official" if upcoming.get("basis") == "reviewed_official" else "Community-reported"
        st.markdown(f"**Next listed round** {upcoming['date']} · {upcoming['label']} · {basis}")
    else:
        st.markdown("**Next listed round** Needs verification")
    st.markdown(f"**Confirm first** {next_step}")
    if st.button("Ask about this program", key=f"m2_ask_{program_id}",
                 help="Sets the program for your next question in Conversation."):
        st.session_state["m2_program_focus"] = (program_id, name)
    focus = st.session_state.get("m2_program_focus")
    if focus and focus[0] == program_id:
        st.caption("Selected in Conversation")


def official_application_round(program, profile, sources, report, as_of):
    if program is None:
        return None
    deadline = next((check for check in report["checks"] if check["rule_id"] == "deadline"), None)
    if not deadline or not deadline["source_ids"]:
        return None
    if set(evidence_ids(program, "deadline", sources, profile)) != set(deadline["source_ids"]):
        return None
    round_ = min((row for row in applicable_deadline_rounds(profile, program) if row.date >= as_of),
                 key=lambda row: row.date, default=None)
    if round_:
        return {"date": round_.date.isoformat(), "label": round_.label, "basis": "reviewed_official"}
    return None


def render_formal_recommendations(result, programs, names, sources, history, *, selected_tier="All"):
    filtered = [item for item in result["recommendations"] if selected_tier in {"All", item["tier"]}]
    if not filtered:
        return
    st.markdown("**Formal matches**")
    profile = ApplicantProfile.model_validate(result.get("profile_summary") or {})
    as_of = date.fromisoformat(result["as_of_date"])
    by_id = {program.program_id: program for program in programs}
    for item in filtered:
        prog_name = names[item["program_id"]]
        report = item["checks"]
        budget_status = next(check["status"] for check in report["checks"] if check["rule_id"] == "tuition")
        upcoming = official_application_round(by_id.get(item["program_id"]), profile, sources, report, as_of)
        next_step = ("Review the application checklist and confirm current requirements with the university."
                     if upcoming and upcoming["date"] != result["as_of_date"]
                     else "Confirm the application deadline and cutoff time with the university.")
        with st.container(border=True):
            render_recommendation_summary(item["program_id"], prog_name, item["tier"], formal=True, tuition=report["tuition"],
                                          budget_status=budget_status, upcoming=upcoming, next_step=next_step)
            with st.expander("Details and sources"):
                st.caption("Copy program name to ask in Conversation:")
                st.code(prog_name, language=None)
                st.markdown(f"[Official program website]({item['identity']['official_url']})")
                if grade := item.get("opencs_grade"):
                    st.caption(f"[OpenCS category {grade}]({OPENCS_GRADE_URL})")
                st.write(item["planning_reason"])
                render_admission_history(history, item["program_id"])
                tuition = item["checks"]["tuition"]
                st.write(f"Full-program tuition · {format_tuition(tuition)}")
                st.caption(f"Published rate year {tuition['rate_year']} · {tuition['formula']}")
                for assumption in tuition["assumptions"]:
                    st.caption(assumption)
                for feature in item["goal_features"]:
                    st.write(feature["statement"])
                for limitation in item["limitations"]:
                    st.caption(limitation)
                show_table([{"Check": RULE_NAMES.get(check["rule_id"], check["rule_id"]),
                             "Status": STATUS[check["status"]], "Reason": check["explanation"]}
                            for check in item["checks"]["checks"]])
                st.write("**Application checklist**")
                for material in item["application_materials"]:
                    st.write("• " + material)
                for sid in sorted({sid for check in item["checks"]["checks"] for sid in check["source_ids"]}):
                    source = sources[sid]
                    show_citation({"source_id": sid, "url": str(source.url),
                                   "retrieved_at": source.retrieved_at.isoformat(), "quote": source.fact_summary})
                for citation in item["citations"]:
                    show_citation(citation)


def render_verification(result, names, sources, history, broad):
    st.write(f"**Pending verification ({len(result['pending_verification'])})**")
    pending_details=result['pending_verification']
    shown_on_recommendations = {item["program_id"] for item in result["recommendations"]}
    if broad:
        shown_on_recommendations.update(item["program_id"] for item in result["preliminary_recommendations"])
    excluded = {item["program_id"] for item in result.get("preliminary_excluded", [])}
    pending_history = set(history.snapshot.programs) - shown_on_recommendations - excluded if history else set()
    if broad:
        show_table([{'Program':names[i['program_id']],'Missing evidence':', '.join(i['missing_fields'])} for i in pending_details])
        pending_details = [item for index, item in enumerate(pending_details)
                           if index < 5 or item["program_id"] in pending_history]
        if len(pending_details) > 5:
            st.caption('Detailed checks cover the first five pending records and additional records with local applicant history.')
        else:
            st.caption('Detailed checks cover the first five pending records. The session JSON contains the full assessment.')
    for item in pending_details:
        with st.expander(names[item["program_id"]]):
            report = item["report"]
            reviewed_identity = any(check["rule_id"] == "identity" and check["source_ids"] for check in report["checks"])
            program_site_label = "Official program website" if reviewed_identity else "Listed program website"
            st.markdown(f"[{program_site_label}]({item['identity']['official_url']})")
            st.write("Needs verification:", ", ".join(item["missing_fields"]))
            if item["program_id"] in pending_history:
                render_admission_history(history, item["program_id"])
            tuition = report["tuition"]
            st.write(f"Full-program tuition: {format_tuition(tuition)}")
            st.caption(f"Rate year: {tuition['rate_year'] or 'Unknown'} · {tuition['formula'] or 'Full-program calculation unavailable'}")
            for assumption in tuition["assumptions"]: st.caption(assumption)
            st.caption("Published-rate estimate only. Future increases and living costs are excluded; mandatory fees may be separate or unknown.")
            show_table([{"Check": RULE_NAMES.get(c["rule_id"], c["rule_id"]), "Status": STATUS[c["status"]],
                "Reason": c["explanation"]} for c in report["checks"]])
            for sid in sorted({sid for c in report["checks"] for sid in c["source_ids"]}):
                source = sources[sid]
                show_citation({"source_id": sid, "url": str(source.url), "retrieved_at": source.retrieved_at.isoformat(), "quote": source.source_excerpt})
    with st.expander(f"Excluded by verified hard checks ({len(result['excluded'])})"):
        for item in result["excluded"]:
            st.write(names[item["program_id"]])
            for reason in item["reasons"]: st.caption(reason)
    if result.get('preliminary_excluded'):
        with st.expander(f"Additional screening findings ({len(result['preliminary_excluded'])})"):
            for item in result['preliminary_excluded']:
                st.write(names[item['program_id']])
                for check in item['reasons']:
                    st.caption(check['basis'] + ': ' + check['explanation'])
    if result["observations"]:
        st.write("**Evidence-backed follow-up observations**")
        for item in result["observations"]:
            st.write(f"{names[item['program_id']]} — {RULE_NAMES.get(item['rule_id'], item['rule_id'])}: {item['explanation']}")
            for c in item["citations"]: show_citation(c)
    if result["validation_errors"]:
        with st.expander("Blocked or corrected model output"):
            st.json(result["validation_errors"])


def render_broad_recommendations(result, *, history=None, selected_tier="All"):
    items = [item for item in result["preliminary_recommendations"]
             if selected_tier == "All" or suggested_tier(item)["label"] == selected_tier]
    if not items:
        return
    st.markdown("**Planning matches**")
    pending = {item["program_id"]: item["report"] for item in result["pending_verification"]}
    budget = result.get("profile_summary", {}).get("tuition_budget_usd")
    for item in sorted(items, key=lambda row: PLANNING_TIERS.index(suggested_tier(row)["label"])):
        identity, checks, tier = item["identity"], item["checks"], suggested_tier(item)
        name = f"{identity['university']} — {identity['program_name']}"
        report = pending.get(item["program_id"], {})
        statuses = {check["rule_id"]: check["status"] for check in checks["checks"]}
        upcoming = checks["next_listed_round"]
        if statuses.get("tuition") == "unknown":
            next_step = ("Add your full-program tuition budget to check affordability." if budget is None
                         else "Confirm the full-program tuition with the university.")
        elif not upcoming or upcoming.get("basis") != "reviewed_official" or statuses.get("deadline") == "unknown":
            next_step = "Confirm the application deadline and cutoff time on the university website."
        else:
            official_unknown = {check["rule_id"] for check in report.get("checks", []) if check["status"] == "unknown"}
            for rule, action in (
                ("english", "Check the university's English test requirements for your intake."),
                ("gre", "Check the university's GRE policy for your intake."),
                ("gpa", "Confirm the GPA requirement and how the university calculates it."),
                ("prerequisites", "Compare your coursework with the published prerequisites."),
                ("degree", "Confirm that your degree meets the program's requirements."),
            ):
                if rule in official_unknown:
                    next_step = action
                    break
            else:
                next_step = "Review the university's eligibility requirements and application checklist."
        with st.container(border=True):
            render_recommendation_summary(item["program_id"], name, tier["label"], formal=False, tuition=report.get("tuition"),
                                          budget_status=statuses.get("tuition"), upcoming=upcoming, next_step=next_step)
            with st.expander("Details and sources"):
                st.caption("Copy program name to ask in Conversation:")
                st.code(name, language=None)
                st.markdown(f"[Program website]({identity['official_url']})")
                st.markdown(f"**Planning tier · {tier['label']}**")
                if grade := item.get("opencs_grade"):
                    st.caption(f"[OpenCS category {grade}]({OPENCS_GRADE_URL})")
                if adjustment := tier.get("grade_adjustment"):
                    st.write(adjustment)
                st.write(tier["reason"])
                if fit := item.get("research_fit"):
                    st.markdown(f"**Research fit · {fit['pathway']}**")
                    st.write(fit["summary"])
                    st.write(fit["research_areas"])
                    st.caption(f"Reviewed {fit['reviewed_on']} · [Program requirements]({fit['program_source']}) "
                               f"· [Research groups and faculty]({fit['research_source']})")
                if evidence := tier["history"] or item.get("admission_history_evidence"):
                    cycles = evidence["admission_cycles"]
                    years = f"{min(cycles)}–{max(cycles)}"
                    st.markdown("**Matched historical reports**")
                    st.write(f"GPA band {evidence['gpa_band']} · Reported admits ({evidence['admitted']}) "
                             f"· Reported rejects ({evidence['rejected']})")
                    st.caption(f"[{OPENCS_DP_SOURCE}]({OPENCS_DP_URL}) · {years} · Snapshot {evidence['snapshot_date']}")
                    if evidence["assumed_overall"]:
                        st.caption(f"Overall GPA was assumed for {evidence['assumed_overall']} of these reports.")
                else:
                    render_admission_history(history, item["program_id"])
                if upcoming := checks["next_listed_round"]:
                    source_label = "Official" if upcoming.get("basis") == "reviewed_official" else "Community-reported"
                    st.write(f"{source_label} application round · {upcoming['date']} — {upcoming['label']}")
                for reason in item["reasons"]:
                    st.write(reason["explanation"])
                show_table([{"Check": check["rule_id"].replace("_", " ").title(),
                             "Status": check["status"].replace("_", " "),
                             "Basis": check["basis"].replace("_", " "), "Details": check["explanation"]}
                            for check in checks["checks"]])
                for rule in checks["reported_language"]:
                    st.caption(rule["test_label"] + " — " + rule["summary"])
                for row in checks["listed_rounds"]:
                    st.caption(row["date"] + " — " + row["label"])
                st.caption(f"Reported application fee · {checks['application_fee'] or 'Unknown'}")
                st.markdown(f"[Reported application portal]({checks['application_url']}) · "
                            f"[CS Grad tracker snapshot]({checks['source_url']})")
                st.caption(f"Tracker snapshot {checks['source_date']} · {checks['source_intake']}")


def render_history_coverage(history, result, names):
    covered = history.covered_candidates(result)
    with st.expander("Compare candidates by historical sample coverage"):
        st.caption(f"GPA band {history.band_label}. Includes candidates with at least {MINIMUM_BAND_REPORTS} "
                   f"reported decisions in this band. [{OPENCS_DP_SOURCE}]({OPENCS_DP_URL})")
        if covered:
            show_table([{"Program": names[program_id], "Assessment": status, "Reports": counts.total,
                         "Reported admits": counts.admitted, "Reported rejects": counts.rejected}
                        for program_id, status, counts in covered])
            if any(counts.assumed_overall for _, _, counts in covered):
                st.caption("Where the calculation scope was missing, overall GPA was assumed.")
        else:
            st.write("The historical sample in this GPA band is too small to order the current candidates.")


def render_admission_history(history, program_id):
    counts = history.snapshot.programs.get(program_id) if history else None
    if counts is None:
        return
    snapshot = history.snapshot
    scope = "overall GPA" if snapshot.gpa_scope == "overall" else GPA_SCOPE_LABELS[snapshot.gpa_scope].lower()
    cycles = "–".join(str(year) for year in sorted({min(snapshot.cycles), max(snapshot.cycles)}))
    term = snapshot.intake.term.title()
    scale = format(snapshot.gpa_scale.normalize(), "f")
    st.markdown("**Historical applicant comparisons**")
    st.caption(f"{term} {cycles} · {scale}-point {scope} · Snapshot {snapshot.snapshot_date} · "
               f"[{OPENCS_DP_SOURCE}]({OPENCS_DP_URL})")
    if not (counts.admitted or counts.rejected):
        st.caption("No explicit admission decisions with this GPA basis in the local sample.")
        return
    st.write(f"Reported admits ({counts.admitted}) · Reported rejects ({counts.rejected})")
    if counts.assumed_overall:
        report_label = "report" if counts.assumed_overall == 1 else "reports"
        st.caption(f"Overall GPA was assumed for {counts.assumed_overall} {report_label} with a missing calculation scope.")
    st.caption("Self-reported sample counts use the GPA scale and calculation scope. Individual admission chances are unknown.")
    band_counts = history.band_counts(program_id)
    if band_counts is not None:
        if band_counts.total >= MINIMUM_BAND_REPORTS:
            st.write(f"GPA band {history.band_label} · Reported admits ({band_counts.admitted}) "
                     f"· Reported rejects ({band_counts.rejected})")
        else:
            st.caption(f"GPA band {history.band_label} has fewer than {MINIMUM_BAND_REPORTS} reported decisions.")


def show_citation(citation):
    st.markdown(f"[Official source]({citation['url']})")
    st.caption(f"Retrieved: {citation['retrieved_at']} · Source ID: {citation['source_id']}")
    st.code(citation["quote"], language=None)
