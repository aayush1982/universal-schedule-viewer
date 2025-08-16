import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from io import StringIO
import plotly.io as pio
from typing import List, Tuple, Optional
import os

# ========================= Streamlit UI Config =========================
st.set_page_config(layout="wide", page_title="Universal Schedule Viewer")
st.title("📊 Universal Schedule Viewer")
st.markdown("Works with any subset of Supply / Assembly / Erection date pairs. Milestones sheet is optional.")

# ========================= Helpers =========================
PHASE_SPECS: List[Tuple[str, str, str, str]] = [
    ("Supply Start",   "Supply Finish",   "Supply Period",   "Supply"),
    ("Assembly Start", "Assembly Finish", "Assembly Period", "Assembly"),
    ("Erection Start", "Erection Finish", "Erection Period", "Erection"),
]

DATE_LIKE_COLS = {s for pair in PHASE_SPECS for s in pair[:2]}

WEIGHT_CANDIDATES = [
    "Total Weight (MT)", "Total Weight", "Weight (MT)", "Weight", "Erection Weight (MT)",
]

@st.cache_data(show_spinner=False)
def _read_excel(file):
    """Read the first two sheets if present. Return (duct_df, milestones_df_or_None, file_name)."""
    try:
        xls = pd.ExcelFile(file)
        sheet_names = xls.sheet_names
        duct_df = pd.read_excel(xls, sheet_name=0)
        milestones_df = None
        if len(sheet_names) > 1:
            try:
                milestones_df = pd.read_excel(xls, sheet_name=1)
            except Exception:
                milestones_df = None
        # Extract file name
        if hasattr(file, "name"):
            file_name = os.path.splitext(os.path.basename(file.name))[0]
        else:
            file_name = "Uploaded File"
        return duct_df, milestones_df, file_name
    except Exception as e:
        st.error(f"Error loading Excel file: {e}")
        st.stop()


def clean_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = df.columns.astype(str).str.replace("\xa0", " ").str.strip()
    return df


def parse_dates_flex(df: pd.DataFrame, cols: List[str]) -> pd.DataFrame:
    df = df.copy()
    for c in cols:
        if c in df.columns:
            # Attempt flexible parsing; assume month periods mean 1st of month
            s = pd.to_datetime(df[c], errors="coerce")
            # Try common %b-%y fallback where needed
            s2 = pd.to_datetime(df[c].astype(str), format="%b-%y", errors="coerce")
            df[c] = s.fillna(s2)
    return df


def available_phases(df: pd.DataFrame) -> List[Tuple[str, str, str, str]]:
    phases = []
    for start_col, end_col, label, phase in PHASE_SPECS:
        if start_col in df.columns and end_col in df.columns:
            phases.append((start_col, end_col, label, phase))
    return phases


def pick_weight_col(df: pd.DataFrame) -> Optional[str]:
    for c in WEIGHT_CANDIDATES:
        if c in df.columns:
            return c
    return None


def create_timeline_segment(df: pd.DataFrame, start_col: str, end_col: str, task_type: str, desc_col: str) -> pd.DataFrame:
    seg = df[[desc_col, start_col, end_col]].copy()
    seg.rename(columns={desc_col: "Description", start_col: "Start", end_col: "Finish"}, inplace=True)
    seg["Task Type"] = task_type
    seg = seg.dropna(subset=["Start", "Finish"]) 
    seg = seg[seg["Finish"] >= seg["Start"]]
    return seg


def prepare_monthly_df(phases_df: pd.DataFrame, value_col: str) -> pd.DataFrame:
    if phases_df.empty:
        return pd.DataFrame(columns=["Month", "Phase", "WeightPerDay"]) 

    all_rows = []
    for _, row in phases_df.iterrows():
        start = row["Start"]
        end = row["Finish"]
        if pd.isna(start) or pd.isna(end) or end <= start:
            continue
        total_days = (end - start).days
        val = row[value_col] if value_col and value_col in phases_df.columns else 1.0
        weight_per_day = float(val) / total_days if total_days else 0
        period = pd.date_range(start=start, end=end - pd.Timedelta(days=1), freq="D")
        for day in period:
            all_rows.append({"Date": day, "Phase": row["Phase"], "WeightPerDay": weight_per_day})

    if not all_rows:
        return pd.DataFrame(columns=["Month", "Phase", "WeightPerDay"]) 

    df_all = pd.DataFrame(all_rows)
    df_all["Month"] = df_all["Date"].dt.to_period("M").dt.to_timestamp()
    return df_all.groupby(["Month", "Phase"], as_index=False)["WeightPerDay"].sum()


# ========================= File Uploader =========================
uploaded_file = st.file_uploader("Upload Excel File", type=["xlsx"], help="Sheet-1: data. Sheet-2 (optional): Milestones.")
if uploaded_file is None:
    st.stop()

# ========================= Load & Normalize =========================
duct_df_raw, milestones_df_raw, file_name = _read_excel(uploaded_file)
duct_df = clean_columns(duct_df_raw)
if milestones_df_raw is not None:
    milestones_df = clean_columns(milestones_df_raw)
else:
    milestones_df = None

# Basic description column detection
DESC_COL = "Description" if "Description" in duct_df.columns else duct_df.columns[0]

# Parse dates flexibly
present_pairs = available_phases(duct_df)
duct_df = parse_dates_flex(duct_df, [c for pair in present_pairs for c in pair[:2]])

if not present_pairs:
    st.error("No valid Start/Finish columns found. Expected any of: Supply/Assembly/Erection Start & Finish.")
    st.stop()

# Sidebar controls
with st.sidebar:
    st.subheader("Filters & Options")
    phase_flags = {}
    for start_col, end_col, label, phase in present_pairs:
        phase_flags[phase] = st.checkbox(f"Show {phase}", value=True)

    show_milestones = st.checkbox("Show Milestones (if available)", value=True)
    show_arrows = st.checkbox("Show phase transition arrows", value=True)

# ========================= Build timeline segments =========================
segments = []
for start_col, end_col, label, phase in present_pairs:
    if phase_flags.get(phase, True):
        seg = create_timeline_segment(duct_df, start_col, end_col, label, DESC_COL)
        segments.append(seg)

if not segments:
    st.warning("No phases selected to display.")
    st.stop()

timeline_df = pd.concat(segments, ignore_index=True)

# ========================= Prepare aggregation data =========================
weight_col = pick_weight_col(duct_df)

phase_rows = []
for start_col, end_col, label, phase in present_pairs:
    if not phase_flags.get(phase, True):
        continue
    base = duct_df[[start_col, end_col]].copy()
    base.rename(columns={start_col: "Start", end_col: "Finish"}, inplace=True)
    if weight_col:
        base[weight_col] = duct_df[weight_col]
    base["Phase"] = phase
    base = base.dropna(subset=["Start", "Finish"]).loc[lambda d: d["Finish"] >= d["Start"]]
    phase_rows.append(base)

all_phases = pd.concat(phase_rows, ignore_index=True) if phase_rows else pd.DataFrame(columns=["Start","Finish","Phase"])
monthly_df = prepare_monthly_df(all_phases, value_col=weight_col if weight_col else None)
monthly_cum_df = monthly_df.copy()
if not monthly_cum_df.empty:
    monthly_cum_df["Cumulative"] = monthly_cum_df.groupby("Phase")["WeightPerDay"].cumsum()

# ========================= Tabs =========================
tabs = st.tabs(["📋 Gantt Chart", "📈 Cumulative", "📊 Monthly Heatmap"]) 

# ========================= Tab 1: Gantt Chart =========================
with tabs[0]:
    present_task_types = sorted(timeline_df["Task Type"].unique().tolist(), key=lambda x: ["Supply Period","Assembly Period","Erection Period"].index(x) if x in ["Supply Period","Assembly Period","Erection Period"] else 99)
    color_map = {
        "Supply Period": "rgba(0, 128, 0, 0.5)",
        "Assembly Period": "rgba(255, 165, 0, 0.5)",
        "Erection Period": "rgba(0, 0, 255, 0.5)"
    }

    fig = px.timeline(
        timeline_df,
        x_start="Start",
        x_end="Finish",
        y="Description",
        color="Task Type",
        category_orders={"Task Type": present_task_types},
        color_discrete_map={k: v for k, v in color_map.items() if k in present_task_types},
        height=520,
        title=f"Schedule Gantt - {file_name}"
    )
    fig.update_yaxes(autorange="reversed")

    if show_milestones and milestones_df is not None and not milestones_df.empty:
        m = milestones_df.copy()
        date_col = None
        for dc in ["Month", "Date", "Milestone Month", "Milestone Date"]:
            if dc in m.columns:
                date_col = dc
                break
        if date_col:
            m[date_col] = pd.to_datetime(m[date_col], errors="coerce")
            m = m.dropna(subset=[date_col])
            name_col = "Milestone Name" if "Milestone Name" in m.columns else (m.columns[0] if m.columns[0] != date_col else (m.columns[1] if len(m.columns) > 1 else None))
            for _, row in m.iterrows():
                milestone_date = row[date_col]
                milestone_name = str(row[name_col]) if name_col else "Milestone"
                fig.add_vline(x=milestone_date, line=dict(color="black", dash="dot"), opacity=1)
                fig.add_annotation(x=milestone_date, y=-0.02, xref="x", yref="paper", text=milestone_name,
                                   showarrow=False, font=dict(size=12, color="black"), textangle=-90, align="right", xshift=-10)

    if show_arrows:
        for _, row in duct_df.iterrows():
            y_label = str(row.get(DESC_COL, ""))
            if ("Supply Finish" in duct_df.columns and "Assembly Start" in duct_df.columns and
                pd.notna(row.get("Supply Finish")) and pd.notna(row.get("Assembly Start"))):
                fig.add_annotation(x=row["Assembly Start"], y=y_label, ax=row["Supply Finish"], ay=y_label,
                                   xref="x", yref="y", axref="x", ayref="y",
                                   showarrow=True, arrowhead=3, arrowsize=1, arrowwidth=1, opacity=0.6)
            if ("Assembly Finish" in duct_df.columns and "Erection Start" in duct_df.columns and
                pd.notna(row.get("Assembly Finish")) and pd.notna(row.get("Erection Start"))):
                fig.add_annotation(x=row["Erection Start"], y=y_label, ax=row["Assembly Finish"], ay=y_label,
                                   xref="x", yref="y", axref="x", ayref="y",
                                   showarrow=True, arrowhead=3, arrowsize=1, arrowwidth=1, opacity=0.6)

    fig.update_layout(
        font=dict(size=16),
        xaxis_title="Timeline",
        yaxis_title="Task",
        title_font_size=18,
        margin=dict(l=230, r=40, t=70, b=80),
        legend_title_text="",
        legend=dict(orientation="h", x=0.5, y=1.12, xanchor="center", yanchor="top", bgcolor="rgba(255,255,255,0)"),
    )
    fig.update_xaxes(dtick="M1", tickformat="%b-%y", tickangle=90, showgrid=True, gridwidth=1, gridcolor="lightgrey")
    fig.update_yaxes(tickfont=dict(size=14), showgrid=True, gridcolor="lightgrey", gridwidth=1)

    st.plotly_chart(fig, use_container_width=True)

    html_buffer = StringIO()
    fig.write_html(html_buffer, include_plotlyjs='cdn', full_html=True)
    st.download_button(
        label="⬇️ Download Gantt Chart as HTML",
        data=html_buffer.getvalue().encode('utf-8'),
        file_name=f"{file_name}_gantt.html",
        mime="text/html",
        key="dl_gantt_html",
    )

# ========================= Tab 2: Cumulative =========================
with tabs[1]:
    if monthly_cum_df.empty:
        st.info("Not enough data to compute monthly cumulative values.")
    else:
        fig_cum = px.line(
            monthly_cum_df,
            x="Month",
            y="Cumulative",
            color="Phase",
            markers=True,
            title=f"Cumulative Chart - {file_name}",
            labels={"Cumulative": "Cumulative (MT)" if weight_col else "Cumulative (units)"},
            height=520,
        )
        fig_cum.update_xaxes(dtick="M1", tickformat="%b-%y", tickangle=-90)
        st.plotly_chart(fig_cum, use_container_width=True)

        cum_buffer = StringIO()
        fig_cum.write_html(cum_buffer, include_plotlyjs='cdn', full_html=True)
        st.download_button(
            label="⬇️ Download Cumulative Chart as HTML",
            data=cum_buffer.getvalue().encode('utf-8'),
            file_name=f"{file_name}_cumulative.html",
            mime="text/html",
            key="dl_cum_html",
        )

# ========================= Tab 3: Monthly Heatmap =========================
with tabs[2]:
    if monthly_df.empty:
        st.info("No monthly data available to display a heatmap.")
    else:
        desired_order = [p for _, _, _, p in PHASE_SPECS if p in monthly_df["Phase"].unique()]
        heat_df = (
            monthly_df.pivot(index="Phase", columns="Month", values="WeightPerDay")
            .fillna(0)
            .reindex(desired_order)
        )
        fig_heat = go.Figure(data=go.Heatmap(
            z=heat_df.values,
            x=[d.strftime("%b-%y") for d in heat_df.columns],
            y=heat_df.index,
            colorscale="YlOrRd",
            colorbar_title="Tonnage / Month" if weight_col else "Units / Month",
        ))
        fig_heat.update_layout(title=f"Monthly Heatmap - {file_name}", height=520)
        st.plotly_chart(fig_heat, use_container_width=True)

        heat_buffer = StringIO()
        fig_heat.write_html(heat_buffer, include_plotlyjs='cdn', full_html=True)
        st.download_button(
            label="⬇️ Download Heatmap as HTML",
            data=heat_buffer.getvalue().encode('utf-8'),
            file_name=f"{file_name}_heatmap.html",
            mime="text/html",
            key="dl_heat_html",
        )
