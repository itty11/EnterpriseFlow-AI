"""Streamlit dashboard.  Run:  streamlit run dashboard.py   (API must be running)."""
import os

import pandas as pd
import requests
import streamlit as st

API = os.getenv("API_URL", "http://localhost:8000")
st.set_page_config(page_title="EnterpriseFlow AI", layout="wide")

DEMO_KEYS = {"alice (analyst)": "demo-analyst-key", "bob (manager)": "demo-manager-key",
             "carol (admin)": "demo-admin-key", "dave (viewer)": "demo-viewer-key"}

with st.sidebar:
    st.title("EnterpriseFlow AI")
    who = st.selectbox("Sign in as (demo users)", list(DEMO_KEYS))
    key = st.text_input("API key", DEMO_KEYS[who], type="password")
    st.caption("Demo keys are for local development only.")


def call(method, path, **kw):
    try:
        r = requests.request(method, f"{API}{path}", headers={"X-API-Key": key}, timeout=60, **kw)
    except requests.RequestException as exc:
        st.error(f"API unreachable: {exc}")
        return None
    if r.status_code >= 400:
        st.warning(f"{r.status_code}: {r.json().get('detail', r.text)}")
        return None
    return r.json()


me = call("GET", "/me")
if not me:
    st.stop()
role = me["role"]
st.caption(f"Signed in as **{me['username']}** ({role})")

tabs = st.tabs(["Overview", "Ask the agent", "Approvals", "Agent runs", "Audit log"])

with tabs[0]:
    stats = call("GET", "/stats") if role != "viewer" else None
    if stats:
        c = st.columns(5)
        c[0].metric("Total complaints", stats["total"])
        c[1].metric("Unresolved", stats["unresolved"])
        c[2].metric("Closed / resolved", stats["closed"])
        c[3].metric("Overdue", stats["overdue"])
        c[4].metric("High priority (computed)", stats["high_priority_computed"],
                    help=f"{stats['high_priority_original']} unresolved are HIGH by original priority")
        a, b, d = st.columns(3)
        a.subheader("By category")
        a.bar_chart(pd.Series(stats["by_category"]))
        b.subheader("Sentiment")
        b.bar_chart(pd.Series(stats["by_sentiment"]))
        d.subheader("Status")
        d.bar_chart(pd.Series(stats["by_status"]))
        st.caption(f"As of {stats['as_of']}")
    else:
        st.info("Viewers can only use the policy assistant below.")
    st.subheader("Policy assistant")
    q = st.text_input("Ask about a policy", "What is the refund policy for damaged items?")
    if st.button("Ask policy") and q:
        ans = call("POST", "/policy/ask", json={"question": q})
        if ans:
            st.write(ans["answer"])
            st.caption("Sources: " + (", ".join(ans["citations"]) or "none"))

with tabs[1]:
    if role == "viewer":
        st.info("Your role cannot run the agent.")
    else:
        st.write("Examples: *Show me all unresolved high-priority complaints.* · "
                 "*Find unresolved complaints older than seven days, prioritise them and prepare an escalation report.*")
        req = st.text_area("Request", "Find unresolved complaints older than seven days, prioritise them and "
                                      "prepare an escalation report.", height=80)
        if st.button("Run agent", type="primary") and req:
            with st.spinner("Running workflow…"):
                res = call("POST", "/agent/run", json={"request": req})
            if res:
                st.success(f"Status: {res['status']} · {res['duration_ms']} ms · steps: {' → '.join(res['steps'])}")
                st.markdown(res["answer"])
                with st.expander("Plan and tool calls"):
                    st.json({"plan": res["plan"], "tool_calls": res["tool_calls"], "errors": res["errors"]})

with tabs[2]:
    items = call("GET", "/approvals") if role != "viewer" else None
    for a in items or []:
        with st.expander(f"#{a['id']} · {a['status']} · {a['complaints']} complaints · requested by {a['requested_by']}"):
            st.markdown(a["report"])
            if a["status"] == "pending" and role in ("manager", "admin"):
                note = st.text_input("Note", key=f"n{a['id']}")
                c1, c2 = st.columns(2)
                if c1.button("Approve and send", key=f"a{a['id']}"):
                    st.json(call("POST", f"/approvals/{a['id']}/decide", json={"decision": "approve", "note": note}))
                if c2.button("Reject", key=f"r{a['id']}"):
                    st.json(call("POST", f"/approvals/{a['id']}/decide", json={"decision": "reject", "note": note}))
            elif a["status"] == "pending":
                st.info("Waiting for a manager. The requester cannot approve their own request.")
    if role in ("manager", "admin"):
        st.subheader("Outbox (mock sends)")
        st.dataframe(pd.DataFrame(call("GET", "/outbox") or []), width="stretch")

with tabs[3]:
    runs = call("GET", "/runs") if role != "viewer" else None
    if runs:
        st.dataframe(pd.DataFrame(runs), width="stretch")

with tabs[4]:
    if role in ("manager", "admin"):
        v = call("GET", "/audit/verify")
        if v:
            if v["ok"]:
                st.success(f"Audit chain intact ({v['rows']} rows)")
            else:
                st.error(f"Chain broken at row {v['broken_at']}")
        st.dataframe(pd.DataFrame(call("GET", "/audit") or []), width="stretch")
    else:
        st.info("Audit logs are visible to managers and admins.")
