import html
import sys
import time
from pathlib import Path
import altair as alt
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).parent))   # `streamlit run` does this; test runners don't
from api_client import ApiError, get_info, get_ready, get_schema, stream_query  # noqa: E402

st.set_page_config(
    page_title="SQL Agent",
    page_icon=":material/database:",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Styles ────────────────────────────────────────────────────────────────────
# Neutral, translucent colours so the page works in Streamlit's light and dark themes.
st.markdown("""
<style>
#MainMenu, footer, [data-testid="stDecoration"] { visibility: hidden; }
header[data-testid="stHeader"] { background: transparent; }
.block-container { max-width: 1040px; padding-top: 2.2rem; padding-bottom: 6rem; }

.brand { display: flex; align-items: center; gap: .6rem; margin-bottom: .2rem; }
.brand-mark {
  width: 32px; height: 32px; border-radius: 9px; display: grid; place-items: center;
  background: #4F46E5; color: #fff; font-weight: 700; font-size: 15px;
}
.brand-name { font-weight: 650; font-size: 1.05rem; letter-spacing: -.01em; }
.muted { opacity: .62; font-size: .85rem; }

.conn { border: 1px solid rgba(128,128,128,.22); border-radius: 12px; padding: .75rem .9rem; margin: .4rem 0 1rem; }
.conn-row { display: flex; justify-content: space-between; gap: .5rem; font-size: .84rem; padding: .18rem 0; }
.conn-row span:first-child { opacity: .6; }
.conn-row span:last-child { font-weight: 550; text-align: right; overflow-wrap: anywhere; }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: .4rem; }
.dot.ok { background: #16A34A; } .dot.bad { background: #DC2626; } .dot.unknown { background: #9CA3AF; }

.hero { text-align: center; margin: 9vh 0 1.6rem; }
.hero h1 { font-size: 2rem; font-weight: 700; letter-spacing: -.02em; margin-bottom: .3rem; }
.hero p { opacity: .65; font-size: 1rem; }

.st-key-suggestions button {
  text-align: left; justify-content: flex-start; min-height: 64px; border-radius: 12px;
  border: 1px solid rgba(128,128,128,.25); font-weight: 450;
}
.st-key-suggestions button:hover { border-color: #4F46E5; color: inherit; }
.st-key-suggestions button p { font-size: .92rem; }

.meta { font-size: .84rem; opacity: .7; }
.pill {
  display: inline-flex; align-items: center; gap: .3rem; padding: .12rem .55rem; border-radius: 999px;
  font-size: .8rem; font-weight: 600; margin-right: .5rem;
}
.pill.ok { background: rgba(22,163,74,.12); color: #15803D; }
.pill.warn { background: rgba(217,119,6,.14); color: #B45309; }
.step { border-left: 2px solid rgba(128,128,128,.3); padding: .1rem 0 .6rem .9rem; margin-left: .3rem; }
.step-title { font-weight: 600; font-size: .9rem; }
.step-note { font-size: .85rem; opacity: .75; }
</style>
""", unsafe_allow_html=True)

STEP_LABELS = {
    "generate": "Writing SQL",
    "execute": "Running query",
    "error": "Query failed",
    "reflect": "Reviewing result",
    "done": "Finishing up",
}

DEMO_SUGGESTIONS = [
    "What's the total revenue for each product category?",
    "Who are our top 3 customers by spend?",
    "Which products have never been ordered?",
    "How many orders were cancelled vs completed?",
]


# ── Data loading ──────────────────────────────────────────────────────────────

@st.cache_data(ttl=60, show_spinner=False)
def load_info():
    try:
        return get_info(), None
    except ApiError as e:
        return None, e.friendly


@st.cache_data(ttl=15, show_spinner=False)
def load_ready():
    try:
        return get_ready()
    except ApiError:
        return None


@st.cache_data(ttl=300, show_spinner=False)
def load_schema():
    try:
        return get_schema(), None
    except ApiError as e:
        return None, e.friendly


# ── State ─────────────────────────────────────────────────────────────────────

st.session_state.setdefault("history", [])       # [{question, result, steps, error, elapsed}]
st.session_state.setdefault("pending", None)


def ask(question: str):
    st.session_state.pending = question


def new_chat():
    st.session_state.history = []
    st.session_state.pending = None


# ── Sidebar ───────────────────────────────────────────────────────────────────

info, info_error = load_info()
ready = load_ready()

with st.sidebar:
    st.markdown(
        '<div class="brand"><div class="brand-mark">Q</div>'
        '<div class="brand-name">SQL Agent</div></div>'
        '<div class="muted">Ask questions in plain English. Every query is checked before you see it.</div>',
        unsafe_allow_html=True,
    )
    st.write("")
    st.button("New conversation", icon=":material/add:", use_container_width=True, on_click=new_chat)

    if info:
        checks = (ready or {}).get("checks", {})

        def dot(name):
            c = checks.get(name)
            return "unknown" if c is None else ("ok" if c["ok"] else "bad")

        provider = {"ollama": "Ollama", "azure_openai": "Azure OpenAI"}.get(info["llm_provider"], info["llm_provider"])
        database = "Sandbox (demo data)" if info["demo_data"] else f"{info['dialect']}"
        st.markdown(
            f'<div class="conn">'
            f'<div class="conn-row"><span>Model</span><span><i class="dot {dot("llm")}"></i>{provider} · {info["model"]}</span></div>'
            f'<div class="conn-row"><span>Database</span><span><i class="dot {dot("database")}"></i>{database}</span></div>'
            f'</div>',
            unsafe_allow_html=True,
        )
        if ready and ready.get("status") != "ready":
            problems = [f"{k}: {v['detail']}" for k, v in ready.get("checks", {}).items() if not v["ok"]]
            st.warning("Service degraded — " + "; ".join(problems), icon=":material/warning:")
    else:
        st.error(info_error or "API unavailable.", icon=":material/cloud_off:")

    with st.expander("Settings", icon=":material/tune:"):
        limit = (info or {}).get("max_attempts_limit", 5)
        default = min((info or {}).get("max_attempts", 3), limit)
        max_attempts = st.slider(
            "Max attempts", 1, limit, default,
            help="How many SQL attempts the agent may make, including fixes suggested by the reviewer.",
        )

    schema, schema_error = load_schema() if info else (None, None)
    if schema:
        with st.expander("Schema", icon=":material/table_chart:"):
            for table, cols in schema["tables"].items():
                st.markdown(f"**{table}**")
                st.dataframe(
                    pd.DataFrame([{"column": c["name"], "type": c["type"], "key": "PK" if c["pk"] else ""} for c in cols]),
                    hide_index=True, use_container_width=True,
                )


# ── Rendering helpers ─────────────────────────────────────────────────────────

def chart_for(df: pd.DataFrame):
    """Return a chart spec for simple label → number results, else None."""
    if len(df) < 2 or len(df) > 50:
        return None
    numeric = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and not c.lower().endswith("id")]
    labels = [c for c in df.columns if c not in numeric and not pd.api.types.is_numeric_dtype(df[c])]
    if len(labels) != 1 or not 1 <= len(numeric) <= 3:
        return None
    label = labels[0]
    is_time = pd.to_datetime(df[label], errors="coerce", format="mixed").notna().all()
    return {"kind": "line" if is_time else "bar", "x": label, "y": numeric}


def render_chart(df: pd.DataFrame, chart: dict, idx: int):
    y = chart["y"][0]
    if len(chart["y"]) > 1:
        y = st.selectbox("Measure", chart["y"], key=f"measure_{idx}")
    x = chart["x"]
    if chart["kind"] == "line":
        spec = alt.Chart(df).mark_line(point=True, color="#4F46E5").encode(
            x=alt.X(f"{x}:T", title=None), y=alt.Y(f"{y}:Q", title=y), tooltip=[x, y],
        )
    else:
        # Horizontal bars keep long labels readable and preserve the query's row order
        spec = alt.Chart(df).mark_bar(color="#4F46E5", cornerRadiusEnd=3).encode(
            y=alt.Y(f"{x}:N", sort=None, title=None, axis=alt.Axis(labelLimit=220)),
            x=alt.X(f"{y}:Q", title=y, axis=alt.Axis(tickCount=5, format="~s")),
            tooltip=[x, y],
        ).properties(height=alt.Step(34))
    st.altair_chart(spec, use_container_width=True)


def render_steps(steps: list[dict]):
    for i, s in enumerate(steps, 1):
        title = STEP_LABELS.get(s.get("step"), s.get("title", "Step"))
        note = s.get("title", "")
        if s.get("reasoning") and s.get("step") in ("reflect", "generate"):
            note = s["reasoning"]
        st.markdown(
            f'<div class="step"><div class="step-title">{i}. {title}</div>'
            f'<div class="step-note">{html.escape(note)}</div></div>',
            unsafe_allow_html=True,
        )
        if s.get("sql") and s.get("step") in ("generate", "reflect"):
            st.code(s["sql"], language="sql", wrap_lines=True)
        if s.get("error"):
            st.caption(f":red[{s['error']}]")


def render_answer(entry: dict, idx: int):
    result, steps, error = entry.get("result"), entry.get("steps", []), entry.get("error")

    if error:
        st.error(error, icon=":material/error:")
        return
    if not result:
        st.warning("The agent stopped without returning a result.", icon=":material/warning:")
        return

    rows, cols = result.get("rows", []), result.get("columns", [])
    attempts = result.get("attempts", 0)

    if not result.get("success"):
        st.error(
            f"Couldn't produce a working query after {attempts} attempt(s)."
            + (f"\n\nLast error: {result['error']}" if result.get("error") else ""),
            icon=":material/error:",
        )
        with st.expander("What the agent tried"):
            render_steps(steps)
        return

    # Older APIs don't send "reviewed"; for them every successful answer was reviewed
    reviewed = result.get("reviewed", True)
    if result.get("verified"):
        status = '<span class="pill ok">✓ Verified</span>'
    elif reviewed:
        status = '<span class="pill warn">! Review suggested</span>'
    else:
        status = '<span class="pill warn">Not reviewed</span>'
    meta = f"{len(rows)} row{'s' if len(rows) != 1 else ''} · {attempts} attempt{'s' if attempts != 1 else ''} · {entry.get('elapsed', 0):.1f}s"
    st.markdown(f"{status}<span class='meta'>{meta}</span>", unsafe_allow_html=True)
    if not result.get("verified"):
        st.caption(
            "The reviewer couldn't confirm this answers the question exactly. Check the SQL before relying on it."
            if reviewed else
            "The review step is turned off for faster answers (REFLECT_ON_SUCCESS=false). Check the SQL before relying on it."
        )
    if result.get("truncated"):
        st.caption(f"Showing the first {len(rows)} rows.")

    df = pd.DataFrame(rows, columns=cols) if cols else pd.DataFrame()
    chart = chart_for(df) if not df.empty else None
    tab_names = ["Results"] + (["Chart"] if chart else []) + ["SQL", "Steps"]
    tabs = dict(zip(tab_names, st.tabs(tab_names)))

    with tabs["Results"]:
        if df.empty:
            st.info("The query ran successfully but returned no rows.", icon=":material/info:")
        else:
            st.dataframe(df, hide_index=True, use_container_width=True)
            st.download_button(
                "Download CSV", df.to_csv(index=False).encode("utf-8"),
                file_name="query_result.csv", mime="text/csv",
                icon=":material/download:", key=f"dl_{idx}",
            )
    if chart:
        with tabs["Chart"]:
            render_chart(df, chart, idx)
    with tabs["SQL"]:
        st.code(result.get("sql") or "", language="sql", wrap_lines=True)
    with tabs["Steps"]:
        render_steps(steps)


def run_question(question: str) -> dict:
    """Stream one agent run, showing live progress. Returns a history entry."""
    entry = {"question": question, "steps": [], "result": None, "error": None, "elapsed": 0.0}
    start = time.perf_counter()
    with st.status("Thinking…", expanded=False) as status:
        try:
            for event in stream_query(question, max_attempts):
                if event["type"] == "step":
                    step = event["step"]
                    entry["steps"].append(step)
                    label = STEP_LABELS.get(step.get("step"), "Working")
                    status.update(label=f"{label}…")
                    st.write(f"{label} — {step.get('title', '')}")
                elif event["type"] == "result":
                    entry["result"] = event
        except ApiError as e:
            entry["error"] = e.friendly
        entry["elapsed"] = time.perf_counter() - start

        result = entry["result"]
        if entry["error"] or not result or not result.get("success"):
            status.update(label="Couldn't answer", state="error")
        else:
            status.update(label=f"Answered in {entry['elapsed']:.1f}s", state="complete")
    return entry


# ── Main ──────────────────────────────────────────────────────────────────────

history = st.session_state.history
pending = st.session_state.pending

if not history and not pending:
    st.markdown(
        '<div class="hero"><h1>Ask your data a question</h1>'
        '<p>Answers come from live SQL. You can see the query and every step the agent took.</p></div>',
        unsafe_allow_html=True,
    )
    if info and info.get("demo_data"):
        with st.container(key="suggestions"):
            c1, c2 = st.columns(2)
            for i, q in enumerate(DEMO_SUGGESTIONS):
                (c1 if i % 2 == 0 else c2).button(
                    q, key=f"sug_{i}", use_container_width=True, on_click=ask, args=(q,),
                )

for i, entry in enumerate(history):
    with st.chat_message("user", avatar=":material/person:"):
        st.markdown(entry["question"])
    with st.chat_message("assistant", avatar=":material/database:"):
        render_answer(entry, i)

typed = st.chat_input("Ask a question about your data…", disabled=info is None, max_chars=500)
question = typed or pending

if question:
    st.session_state.pending = None
    with st.chat_message("user", avatar=":material/person:"):
        st.markdown(question)
    with st.chat_message("assistant", avatar=":material/database:"):
        entry = run_question(question)
        render_answer(entry, len(history))
    history.append(entry)
