"""
تصدير BOQ إلى Excel احترافي مع ورقة الحسابات التفصيلية (Calculation Backup / Dim Sheet)
بمعادلات Excel حية مربوطة مباشرة بجدول الكميات (BOQ Summary).

Worksheets generated:
- Worksheet 1: "BOQ" — Itemized POMI/NRM summary BOQ (Quantities linked via live
               cross-sheet formulas `='Calculation Backup'!G...`, Totals via `=E*F`,
               Grand Total via `=SUM(...)`).
- Worksheet 2: "Calculation Backup" — Tender-grade Taking-Off / Dim Sheet showing
               element-by-element dimensions (L × W × H × No.) with live Excel formulas
               and `=SUM(...)` subtotals for consultant audit.
- Worksheet 3+: "Windows Schedule" & "Doors Schedule" (when opening schedules exist),
                with live `=C*D*E` area formulas and `=SUM(...)` totals.
"""
import io
from datetime import date
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
from openpyxl.utils import get_column_letter


SECTION_FILL  = PatternFill("solid", fgColor="2D6A9F")
SUBHDR_FILL   = PatternFill("solid", fgColor="D9E6F2")
SUBTOT_FILL   = PatternFill("solid", fgColor="E8F0FE")
ALT_FILL      = PatternFill("solid", fgColor="F0F4F8")
WHITE_FILL    = PatternFill("solid", fgColor="FFFFFF")
TOTAL_FILL    = PatternFill("solid", fgColor="1A3C5E")
HEADER_FILL   = PatternFill("solid", fgColor="1A3C5E")

WHITE_FONT    = Font(color="FFFFFF", bold=True, name="Calibri", size=11)
HEADER_FONT   = Font(color="FFFFFF", bold=True, name="Calibri", size=12)
TOTAL_FONT    = Font(color="FFFFFF", bold=True, name="Calibri", size=12)
SUBHDR_FONT   = Font(color="1A3C5E", bold=True, name="Calibri", size=11)
SUBTOT_FONT   = Font(color="1A3C5E", bold=True, name="Calibri", size=11)
BODY_FONT     = Font(name="Calibri", size=11)
NOTE_FONT     = Font(name="Calibri", size=10, italic=True, color="555555")

CENTER        = Alignment(horizontal="center", vertical="center")
RIGHT         = Alignment(horizontal="right", vertical="center")
LEFT          = Alignment(horizontal="left",  vertical="center")
THIN          = Side(style="thin", color="CCCCCC")
MED_BLUE      = Side(style="medium", color="1A3C5E")
BORDER        = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
SUBTOT_BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=MED_BLUE)


def _sf(val, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _build_project_payload_from_meta(project_meta: dict) -> dict:
    """Reconstruct the exact project_payload dict consumed by engine.project_boq_bridge.build_inputs."""
    cad = (project_meta or {}).get("confirmed_auto_data") or {}
    num_floors = int(project_meta.get("num_floors") or cad.get("structural_levels") or 2)
    gf_h = _sf(project_meta.get("gf_height"), 4.0) or 4.0
    f1_h = _sf(project_meta.get("f1_height"), 4.0) or 4.0
    f2_h = _sf(project_meta.get("f2_height"), 4.0) or 4.0
    h_db = _sf(cad.get("total_villa_height"), 0.0)
    if h_db > 0:
        total_h = h_db
    else:
        total_h = gf_h + (f1_h if num_floors >= 2 else 0.0) + (f2_h if num_floors >= 3 else 0.0)
        if total_h <= 0:
            total_h = 4.0 * max(1, num_floors)

    exc_depth = _sf(cad.get("excavation_depth") or project_meta.get("excavation_depth"), 1.25) or 1.25
    openings = cad.get("openings") or {}

    return {
        "longest_length": cad.get("longest_length"),
        "longest_width": cad.get("longest_width"),
        "plot_area": cad.get("plot_area"),
        "gf_area": cad.get("gf_area"),
        "external_perimeter": cad.get("external_perimeter"),
        "ext_perimeter": cad.get("ext_perimeter"),
        "roof_perimeter": cad.get("roof_perimeter"),
        "roof_slab_area": cad.get("roof_slab_area"),
        "compound_length": cad.get("compound_length"),
        "total_villa_height": total_h,
        "parapet_height": _sf(cad.get("parapet_height"), 1.0) or 1.0,
        "excavation_depth": exc_depth,
        "neck_column_height": _sf(cad.get("neck_column_height"), 1.0) or 1.0,
        "solid_block_height": _sf(cad.get("solid_block_height"), 1.0) or 1.0,
        "staircase_volume_per_level": _sf(cad.get("staircase_volume_per_level"), 5.2) or 5.2,
        "sog_thickness": _sf(cad.get("sog_thickness"), 0.10) if cad.get("sog_thickness") is not None else 0.10,
        "default_col_length": _sf(cad.get("default_col_length"), 0.60) if cad.get("default_col_length") is not None else 0.60,
        "default_col_width": _sf(cad.get("default_col_width"), 0.20) if cad.get("default_col_width") is not None else 0.20,
        "walls_user_verified": bool(cad.get("walls_user_verified", False)),
        "structural_levels": num_floors,
        "road_base_included": project_meta.get("include_road_base", True) is not False,
        "concrete_grade": project_meta.get("concrete_grade") or "C30/37",
        "solid_block_thickness": project_meta.get("solid_block_thickness") or "200mm",
        "thermal_block_thickness": project_meta.get("thermal_block_thickness") or "200mm",
        "hollow_block_thickness": project_meta.get("hollow_block_thickness") or "100mm",
        "gf_height": gf_h,
        "f1_height": f1_h,
        "f2_height": f2_h,
        "schedules": cad.get("schedules") or {},
        "floors": cad.get("floors") or {},
        "walls": cad.get("walls") or {},
        "openings": openings,
        "total_windows_area": (
            cad.get("total_windows_area")
            if cad.get("total_windows_area") is not None
            else ((openings.get("totals") or {}).get("window_area") or 0.0)
        ),
        "total_doors_count": (
            cad.get("total_doors_count")
            if cad.get("total_doors_count") is not None
            else ((openings.get("totals") or {}).get("door_count") or 0.0)
        ),
    }


def _build_calculation_backup_sheet(
    wb: Workbook,
    project_name: str,
    project_meta: dict,
) -> dict[str, tuple[str, float]]:
    """
    Create Worksheet 2: 'Calculation Backup' (Tender Taking-Off / Dim Sheet) with live
    Excel formulas (=C*D*E*F, =SUM(...)) for every structural, masonry, finish, and
    opening trade.

    Returns `link_map`: { nrm_code: (cell_ref_on_backup_sheet, expected_numeric_value) }
    so Worksheet 1 ('BOQ') can link Quantity cells directly via `='Calculation Backup'!G{row}`.
    """
    from engine.project_boq_bridge import build_inputs

    payload = _build_project_payload_from_meta(project_meta)
    base, floors, _meta = build_inputs(payload)

    ws = wb.create_sheet("Calculation Backup")
    col_widths = [12, 34, 13, 13, 15, 13, 16, 36]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    ws.merge_cells("A1:H1")
    ws["A1"] = f"Tender Calculation Backup (Taking-Off / Dim Sheet) — {project_name}"
    ws["A1"].font = Font(bold=True, size=14, color="1A3C5E", name="Calibri")
    ws["A1"].alignment = CENTER
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:H2")
    ws["A2"] = (
        f"Date: {date.today().strftime('%d %B %Y')}  |  Concrete Grade: {payload.get('concrete_grade', 'C30/37')}  |  "
        "All cells in Column G are live Excel formulas linked to the Summary BOQ"
    )
    ws["A2"].font = NOTE_FONT
    ws["A2"].alignment = CENTER
    ws.row_dimensions[2].height = 18

    headers = [
        "NRM Code",
        "Element / Mark",
        "Length (m)",
        "Width (m)",
        "Height / Depth (m)",
        "No. / Factor",
        "Quantity",
        "Unit & Formula Basis",
    ]
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=c, value=h)
        cell.fill, cell.font, cell.alignment, cell.border = HEADER_FILL, HEADER_FONT, CENTER, BORDER
    ws.row_dimensions[4].height = 22

    link_map: dict[str, tuple[str, float]] = {}
    r = 5

    def add_section(title: str):
        nonlocal r
        ws.merge_cells(f"A{r}:H{r}")
        cell = ws.cell(row=r, column=1, value=title)
        cell.fill, cell.font, cell.alignment, cell.border = SECTION_FILL, WHITE_FONT, LEFT, BORDER
        ws.row_dimensions[r].height = 20
        r += 1

    def add_row(code, elem, length, width, depth, factor, qty_formula, basis, is_subtotal=False, num_fmt="#,##0.00"):
        nonlocal r
        vals = [code, elem, length, width, depth, factor, qty_formula, basis]
        fill = SUBTOT_FILL if is_subtotal else (ALT_FILL if r % 2 == 0 else WHITE_FILL)
        font = SUBTOT_FONT if is_subtotal else BODY_FONT
        border = SUBTOT_BORDER if is_subtotal else BORDER
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=c, value=v)
            cell.fill, cell.font, cell.border = fill, font, border
            if c == 1:
                cell.alignment = CENTER
            elif c in (3, 4, 5, 6, 7):
                cell.alignment = RIGHT
                if isinstance(v, (int, float)) or (isinstance(v, str) and v.startswith("=")):
                    cell.number_format = num_fmt if c == 7 else "0.00"
            else:
                cell.alignment = LEFT
        ws.row_dimensions[r].height = 19 if is_subtotal else 18
        written_row = r
        r += 1
        return written_row

    # ── 0. Project Geometry & Engineering Parameters ─────────────────────────
    add_section("0. Project Geometry & Taking-Off Parameters (Reference Inputs)")
    params = [
        ("PARAM", "Building Overall Longest Length", round(_sf(base.get("longest_length")), 2), "m"),
        ("PARAM", "Building Overall Longest Width", round(_sf(base.get("longest_width")), 2), "m"),
        ("PARAM", "Ground Floor Built-Up Area (GF Area)", round(_sf(base.get("gf_area")), 2), "m²"),
        ("PARAM", "Building External Perimeter", round(_sf(base.get("ext_perimeter")), 2), "m"),
        ("PARAM", "Plot Area", round(_sf(base.get("plot_area")), 2), "m²"),
        ("PARAM", "Roof Slab Area", round(_sf(base.get("roof_slab_area")), 2), "m²"),
        ("PARAM", "Roof Parapet Perimeter", round(_sf(base.get("roof_perimeter")), 2), "m"),
        ("PARAM", "Compound / Boundary Wall Length", round(_sf(base.get("compound_length")), 2), "m"),
        ("PARAM", "Excavation Depth", round(_sf(base.get("excavation_depth"), 1.25), 2), "m"),
        ("PARAM", "Neck Column Height", round(_sf(base.get("neck_column_height"), 1.0), 2), "m"),
        ("PARAM", "Solid Block Sub-Grade Height", round(_sf(base.get("solid_block_height"), 1.0), 2), "m"),
        ("PARAM", "Slab on Grade (SOG) Thickness", round(_sf(base.get("sog_thickness"), 0.10), 2), "m"),
        ("PARAM", "Total Villa Height (External Finishes)", round(_sf(base.get("total_villa_height")), 2), "m"),
        ("PARAM", "Parapet Height", round(_sf(base.get("parapet_height"), 1.0), 2), "m"),
        ("PARAM", "Number of Structural Levels", int(base.get("structural_levels") or 1), "levels"),
        ("PARAM", "Staircase Volume per Level", round(_sf(base.get("staircase_volume_per_level"), 5.2), 2), "m³/level"),
    ]
    p_cell: dict[str, str] = {}
    for code, label, val, unit in params:
        row_p = add_row(code, label, "", "", "", "", val, unit)
        p_cell[label] = f"G{row_p}"

    c_LL   = p_cell["Building Overall Longest Length"]
    c_LW   = p_cell["Building Overall Longest Width"]
    c_GFA  = p_cell["Ground Floor Built-Up Area (GF Area)"]
    c_PER  = p_cell["Building External Perimeter"]
    c_PLOT = p_cell["Plot Area"]
    c_RA   = p_cell["Roof Slab Area"]
    c_RP   = p_cell["Roof Parapet Perimeter"]
    c_COMP = p_cell["Compound / Boundary Wall Length"]
    c_EXD  = p_cell["Excavation Depth"]
    c_NCH  = p_cell["Neck Column Height"]
    c_SBH  = p_cell["Solid Block Sub-Grade Height"]
    c_SOGT = p_cell["Slab on Grade (SOG) Thickness"]
    c_VH   = p_cell["Total Villa Height (External Finishes)"]
    c_PH   = p_cell["Parapet Height"]
    c_LVLS = p_cell["Number of Structural Levels"]
    c_STV  = p_cell["Staircase Volume per Level"]

    # ── 1. Foundations & Earthworks ──────────────────────────────────────────
    add_section("1. Earthworks & Foundations (Sub-Structure)")
    ll_v = _sf(base.get("longest_length"))
    lw_v = _sf(base.get("longest_width"))
    exd_v = _sf(base.get("excavation_depth"), 1.25)

    # C.1 Excavation: (L+2)*(W+2)*Depth
    exc_val = round((ll_v + 2.0) * (lw_v + 2.0) * exd_v, 2) if (ll_v > 0 and lw_v > 0) else 0.0
    r_exc = add_row(
        "C.1", "Excavation (Footprint + 1.0m Working Space)",
        f"={c_LL}+2", f"={c_LW}+2", f"={c_EXD}", 1,
        f"=IF(AND({c_LL}>0,{c_LW}>0),ROUND(C{r}*D{r}*E{r}*F{r},2),0)",
        "m³  |  (L + 2) × (W + 2) × Depth",
    )
    link_map["C.1"] = (f"G{r_exc}", exc_val)

    # Footings: PCC (D.1), Concrete (D.3), Bitumen (F.1)
    footings = base.get("foundations_schedule") or []
    if footings:
        # D.3 Foundation Concrete
        start_fc = r
        fc_total = 0.0
        for idx, f in enumerate(footings, 1):
            mk = f.get("mark") or f"F{idx}"
            fl, fw, fd, cnt = _sf(f.get("length_m")), _sf(f.get("width_m")), _sf(f.get("depth_m")), int(_sf(f.get("count")))
            fc_total += fl * fw * fd * cnt
            add_row("D.3", f"Footing {mk} — RC Concrete", fl, fw, fd, cnt, f"=ROUND(C{r}*D{r}*E{r}*F{r},2)", "m³  |  L × W × D × No.")
        r_fc_tot = add_row("D.3", "SUBTOTAL — Foundation Concrete", "", "", "", "", f"=ROUND(SUM(G{start_fc}:G{r-1}),2)", "m³  |  SUM of Footings", is_subtotal=True)
        link_map["D.3"] = (f"G{r_fc_tot}", round(fc_total, 2))

        # D.1 Foundation PCC (Blinding): (L+0.2)*(W+0.2)*0.10*Count
        start_fpcc = r
        fpcc_total = 0.0
        for idx, f in enumerate(footings, 1):
            mk = f.get("mark") or f"F{idx}"
            fl, fw, cnt = _sf(f.get("length_m")), _sf(f.get("width_m")), int(_sf(f.get("count")))
            fpcc_total += (fl + 0.2) * (fw + 0.2) * 0.10 * cnt
            add_row("D.1", f"Footing {mk} — PCC Blinding (+0.2m)", round(fl + 0.2, 2), round(fw + 0.2, 2), 0.10, cnt, f"=ROUND(C{r}*D{r}*E{r}*F{r},2)", "m³  |  (L+0.2) × (W+0.2) × 0.10 × No.")
        r_fpcc_tot = add_row("D.1", "SUBTOTAL — Foundation PCC (Blinding)", "", "", "", "", f"=ROUND(SUM(G{start_fpcc}:G{r-1}),2)", "m³  |  SUM of Blinding", is_subtotal=True)
        link_map["D.1"] = (f"G{r_fpcc_tot}", round(fpcc_total, 2))

        # F.1 Foundation Bitumen: (L*W + 2*(L+W)*D)*Count
        start_fbit = r
        fbit_total = 0.0
        for idx, f in enumerate(footings, 1):
            mk = f.get("mark") or f"F{idx}"
            fl, fw, fd, cnt = _sf(f.get("length_m")), _sf(f.get("width_m")), _sf(f.get("depth_m")), int(_sf(f.get("count")))
            fbit_total += ((fl * fw) + 2.0 * (fl + fw) * fd) * cnt
            add_row("F.1", f"Footing {mk} — Bitumen Tanking", fl, fw, fd, cnt, f"=ROUND(((C{r}*D{r})+(2*(C{r}+D{r})*E{r}))*F{r},2)", "m²  |  (L×W + 2(L+W)D) × No.")
        r_fbit_tot = add_row("F.1", "SUBTOTAL — Foundation Bitumen", "", "", "", "", f"=ROUND(SUM(G{start_fbit}:G{r-1}),2)", "m²  |  SUM of Footing Bitumen", is_subtotal=True)
        link_map["F.1"] = (f"G{r_fbit_tot}", round(fbit_total, 2))
    else:
        r_fc_tot = add_row("D.3", "Foundation Concrete (No Footing Schedule Extracted)", 0, 0, 0, 0, 0.0, "m³")
        r_fpcc_tot = add_row("D.1", "Foundation PCC (No Footing Schedule Extracted)", 0, 0, 0, 0, 0.0, "m³")
        link_map["D.3"] = (f"G{r_fc_tot}", 0.0)
        link_map["D.1"] = (f"G{r_fpcc_tot}", 0.0)

    # Neck Columns (D.4 Concrete & F.2 Bitumen)
    neck_cols = base.get("neck_columns_schedule") or []
    nch_v = _sf(base.get("neck_column_height"), 1.0)
    if neck_cols:
        start_nc = r
        nc_total = 0.0
        for idx, nc in enumerate(neck_cols, 1):
            mk = nc.get("mark") or f"NC{idx}"
            nl, nw, cnt = _sf(nc.get("length_m")), _sf(nc.get("width_m")), int(_sf(nc.get("count")))
            nc_total += nl * nw * nch_v * cnt
            add_row("D.4", f"Neck Column {mk} — RC Concrete", nl, nw, f"={c_NCH}", cnt, f"=ROUND(C{r}*D{r}*E{r}*F{r},2)", "m³  |  L × W × H × No.")
        r_nc_tot = add_row("D.4", "SUBTOTAL — Neck Column Concrete", "", "", "", "", f"=ROUND(SUM(G{start_nc}:G{r-1}),2)", "m³  |  SUM of Neck Columns", is_subtotal=True)
        link_map["D.4"] = (f"G{r_nc_tot}", round(nc_total, 2))

        start_ncb = r
        ncb_total = 0.0
        for idx, nc in enumerate(neck_cols, 1):
            mk = nc.get("mark") or f"NC{idx}"
            nl, nw, cnt = _sf(nc.get("length_m")), _sf(nc.get("width_m")), int(_sf(nc.get("count")))
            ncb_total += 2.0 * (nl + nw) * nch_v * cnt
            add_row("F.2", f"Neck Column {mk} — Bitumen", nl, nw, f"={c_NCH}", cnt, f"=ROUND(2*(C{r}+D{r})*E{r}*F{r},2)", "m²  |  2(L+W) × H × No.")
        r_ncb_tot = add_row("F.2", "SUBTOTAL — Neck Column Bitumen", "", "", "", "", f"=ROUND(SUM(G{start_ncb}:G{r-1}),2)", "m²  |  SUM of Neck Bitumen", is_subtotal=True)
        link_map["F.2"] = (f"G{r_ncb_tot}", round(ncb_total, 2))
    else:
        r_nc_tot = add_row("D.4", "Neck Column Concrete (None)", 0, 0, 0, 0, 0.0, "m³")
        link_map["D.4"] = (f"G{r_nc_tot}", 0.0)

    # C.4 Anti-Termite, C.5 Polyethylene, C.3 Road Base
    atf_val = round(ll_v * lw_v, 2)
    r_atf = add_row("C.4", "Anti-Termite (Foundations)", f"={c_LL}", f"={c_LW}", "", 1, f"=ROUND(C{r}*D{r},2)", "m²  |  L × W")
    link_map["C.4"] = (f"G{r_atf}", atf_val)

    pf_val = round(_sf(link_map["D.1"][1]) / 0.10, 2) if _sf(link_map["D.1"][1]) > 0 else 0.0
    r_pf = add_row("C.5", "Polyethylene Sheet (Foundations)", "", "", 0.10, 1, f"=IF(G{r_fpcc_tot}>0,ROUND(G{r_fpcc_tot}/0.10,2),0)", "m²  |  Foundation PCC / 0.10m")
    link_map["C.5"] = (f"G{r_pf}", pf_val)

    rb_on = payload.get("road_base_included", True) is not False
    rb_val = round(ll_v * lw_v * 0.25, 2) if rb_on else 0.0
    r_rb = add_row("C.3", "Road Base (250mm Sub-Grade Fill)", f"={c_LL}", f"={c_LW}", 0.25 if rb_on else 0.0, 1, f"=ROUND(C{r}*D{r}*E{r},2)", "m³  |  L × W × 0.25m")
    link_map["C.3"] = (f"G{r_rb}", rb_val)

    # ── 2. Tie Beams, Slab on Grade & Sub-Grade Blockwork ────────────────────
    add_section("2. Tie Beams, Slab on Grade & Sub-Grade Block Work")
    tb_l = round(_sf(base.get("tb_total_length")), 2)
    tb_w = round(_sf(base.get("tb_width"), 0.30), 2)
    tb_d = round(_sf(base.get("tb_depth"), 0.60), 2)

    tb_conc_val = round(tb_l * tb_w * tb_d, 2)
    r_tbc = add_row("D.5", "Tie Beam RC Concrete", tb_l, tb_w, tb_d, 1, f"=ROUND(C{r}*D{r}*E{r}*F{r},2)", "m³  |  Total Length × W × D")
    link_map["D.5"] = (f"G{r_tbc}", tb_conc_val)

    tb_pcc_val = round(tb_l * (tb_w + 0.20) * 0.10, 2)
    r_tbpcc = add_row("D.2", "Tie Beam PCC Blinding (+0.20m)", tb_l, round(tb_w + 0.20, 2), 0.10, 1, f"=ROUND(C{r}*D{r}*E{r},2)", "m³  |  Length × (W+0.20) × 0.10")
    link_map["D.2"] = (f"G{r_tbpcc}", tb_pcc_val)

    tb_bit_val = round(tb_l * tb_d * 2.0, 2)
    r_tbbit = add_row("F.3", "Tie Beam Bitumen (2 Faces)", tb_l, "", tb_d, 2, f"=ROUND(C{r}*E{r}*F{r},2)", "m²  |  Length × D × 2 Faces")
    link_map["F.3"] = (f"G{r_tbbit}", tb_bit_val)

    # C.2 Backfill = MAX(0, (L+2)*(W+2)*(Depth+0.15) - (Found Conc + Found PCC + TB Conc + TB PCC + Neck Conc))
    exc_area_v = (ll_v + 2.0) * (lw_v + 2.0) if (ll_v > 0 and lw_v > 0) else 0.0
    sub_conc_sum = _sf(link_map["D.3"][1]) + _sf(link_map["D.1"][1]) + tb_conc_val + tb_pcc_val + _sf(link_map["D.4"][1])
    bf_val = round(max(exc_area_v * (exd_v + 0.15) - sub_conc_sum, 0.0), 2)
    r_bf = add_row(
        "C.2", "Backfill (Excavation Vol − Sub-Structure Concrete)",
        f"={c_LL}+2", f"={c_LW}+2", f"={c_EXD}+0.15", 1,
        f"=ROUND(MAX(0,(C{r}*D{r}*E{r})-(G{r_fc_tot}+G{r_fpcc_tot}+G{r_tbc}+G{r_tbpcc}+G{r_nc_tot})),2)",
        "m³  |  (L+2)(W+2)(D+0.15) − Σ Sub-Concrete",
    )
    link_map["C.2"] = (f"G{r_bf}", bf_val)

    gfa_v = _sf(base.get("gf_area"))
    sogt_v = _sf(base.get("sog_thickness"), 0.10)
    sog_val = round(gfa_v * 1.1 * sogt_v, 2)
    r_sog = add_row("D.6", "Slab on Grade Concrete", f"={c_GFA}", "", f"={c_SOGT}", 1.10, f"=ROUND(C{r}*E{r}*F{r},2)", "m³  |  GF Area × 1.10 × Thickness")
    link_map["D.6"] = (f"G{r_sog}", sog_val)

    per_v = _sf(base.get("ext_perimeter"))
    sbh_v = _sf(base.get("solid_block_height"), 1.0)
    sbw_val = round(per_v * 0.9 * sbh_v, 2)
    r_sbw = add_row("E.1", "Solid Block Work (Sub-Grade)", f"={c_PER}", "", f"={c_SBH}", 0.90, f"=ROUND(C{r}*E{r}*F{r},2)", "m²  |  Perimeter × 0.90 × Height")
    link_map["E.1"] = (f"G{r_sbw}", sbw_val)

    bwb_val = round(per_v * sbh_v * 2.0, 2)
    r_bwb = add_row("F.4", "Block Work Bitumen (2 Faces)", f"={c_PER}", "", f"={c_SBH}", 2.0, f"=ROUND(C{r}*E{r}*F{r},2)", "m²  |  Perimeter × Height × 2 Faces")
    link_map["F.4"] = (f"G{r_bwb}", bwb_val)

    attb_val = round(gfa_v * 1.1, 2)
    r_attb = add_row("C.6", "Anti-Termite (Tie Beam / SOG)", f"={c_GFA}", "", "", 1.10, f"=ROUND(C{r}*F{r},2)", "m²  |  GF Area × 1.10")
    link_map["C.6"] = (f"G{r_attb}", attb_val)

    ptb_val = round(attb_val + (tb_pcc_val / 0.10 if tb_pcc_val > 0 else 0.0), 2)
    r_ptb = add_row("C.7", "Polyethylene Sheet (Tie Beam / SOG)", "", "", "", 1, f"=ROUND(G{r_attb}+IF(G{r_tbpcc}>0,G{r_tbpcc}/0.10,0),2)", "m²  |  SOG Area + TB PCC / 0.10m")
    link_map["C.7"] = (f"G{r_ptb}", ptb_val)

    # ── 3. Super-Structure: Columns (All Floors) ─────────────────────────────
    add_section("3. Super-Structure — Reinforced Concrete Columns (incl. Shear / Core Walls)")
    col_levels = [
        ("gf",   "D.7.1", "GF → 1st Floor"),
        ("1f",   "D.7.2", "1st → 2nd Floor"),
        ("roof", "D.7.3", "Roof Level"),
    ]
    for fk, nrm_code, lbl_lvl in col_levels:
        fl_data = floors.get(fk)
        if not fl_data:
            continue
        col_list = fl_data.get("columns_schedule") or []
        fh = round(_sf(fl_data.get("floor_height"), 4.0), 2)
        if col_list:
            start_c = r
            c_tot = 0.0
            for idx, col in enumerate(col_list, 1):
                mk = col.get("mark") or f"C{idx}"
                cl, cw, cnt = _sf(col.get("length_m")), _sf(col.get("width_m")), _sf(col.get("count"))
                c_tot += cl * cw * fh * cnt
                add_row(nrm_code, f"Column {mk} ({lbl_lvl})", cl, cw, fh, cnt, f"=ROUND(C{r}*D{r}*E{r}*F{r},2)", "m³  |  L × W × H × No.")
            r_ct = add_row(nrm_code, f"SUBTOTAL — Columns ({lbl_lvl})", "", "", "", "", f"=ROUND(SUM(G{start_c}:G{r-1}),2)", "m³  |  SUM of Floor Columns", is_subtotal=True)
            link_map[nrm_code] = (f"G{r_ct}", round(c_tot, 2))
        else:
            r_ct = add_row(nrm_code, f"Columns ({lbl_lvl}) — None Extracted", 0, 0, fh, 0, 0.0, "m³")
            link_map[nrm_code] = (f"G{r_ct}", 0.0)

    # ── 4. Super-Structure: Suspended Slabs, Beams, Staircase & Parapet ──────
    add_section("4. Super-Structure — Suspended Slabs, Beams, Staircase & Parapet")
    slab_specs = [
        ("1f",   "D.8.1", "D.9.1", "1st Floor"),
        ("2f",   "D.8.2", "D.9.2", "2nd Floor"),
        ("roof", "D.8.3", "D.9.3", "Roof"),
    ]
    for fk, b_code, s_code, lbl_lvl in slab_specs:
        fl_data = floors.get(fk)
        if not fl_data:
            continue
        # Beams
        b_list = fl_data.get("beams_schedule") or []
        if b_list:
            start_b = r
            b_tot = 0.0
            for idx, bm in enumerate(b_list, 1):
                mk = bm.get("mark") or f"B{idx}"
                bl, bw, bd, cnt = _sf(bm.get("length_m")), _sf(bm.get("width_m")), _sf(bm.get("depth_m")), int(_sf(bm.get("count"), 1))
                b_tot += bl * bw * bd * cnt
                add_row(b_code, f"Beam {mk} ({lbl_lvl})", bl, bw, bd, cnt, f"=ROUND(C{r}*D{r}*E{r}*F{r},2)", "m³  |  Length × W × D × No.")
            r_bt = add_row(b_code, f"SUBTOTAL — Beams ({lbl_lvl})", "", "", "", "", f"=ROUND(SUM(G{start_b}:G{r-1}),2)", "m³  |  SUM of Floor Beams", is_subtotal=True)
            link_map[b_code] = (f"G{r_bt}", round(b_tot, 2))
        else:
            r_bt = add_row(b_code, f"Beams ({lbl_lvl}) — None Extracted", 0, 0, 0, 0, 0.0, "m³")
            link_map[b_code] = (f"G{r_bt}", 0.0)

        # Slab concrete
        sa = round(_sf(fl_data.get("slab_area")), 2)
        sthk = round(max(_sf(fl_data.get("slab_thickness"), 0.25), 0.25), 2)
        svol = round(sa * sthk, 2)
        r_sl = add_row(s_code, f"Suspended Slab Concrete ({lbl_lvl})", sa, "", sthk, 1, f"=ROUND(C{r}*E{r}*F{r},2)", "m³  |  Slab Area × Thickness")
        link_map[s_code] = (f"G{r_sl}", svol)

    # D.10 Staircase Concrete
    lvls_v = int(base.get("structural_levels") or 1)
    stv_v = _sf(base.get("staircase_volume_per_level"), 5.2)
    stair_val = round(max(lvls_v - 1, 0) * stv_v, 2)
    r_st = add_row("D.10", "Staircase Concrete (Flights & Landings)", "", "", f"={c_STV}", f"=MAX({c_LVLS}-1,0)", f"=ROUND(E{r}*F{r},2)", "m³  |  Vol/Level × (Levels − 1)")
    link_map["D.10"] = (f"G{r_st}", stair_val)

    # E.4 Parapet Block Work & D.11 Parapet Concrete Coping
    rp_v = _sf(base.get("roof_perimeter"))
    ph_v = _sf(base.get("parapet_height"), 1.0)
    pb_val = round(rp_v * ph_v, 2)
    r_pb = add_row("E.4", "Parapet Block Work", f"={c_RP}", "", f"={c_PH}", 1, f"=ROUND(C{r}*E{r},2)", "m²  |  Roof Perimeter × Parapet Height")
    link_map["E.4"] = (f"G{r_pb}", pb_val)

    pc_val = round(rp_v * 0.20 * 0.20, 2)
    r_pc = add_row("D.11", "Parapet Concrete Coping (200×200mm)", f"={c_RP}", 0.20, 0.20, 1, f"=ROUND(C{r}*D{r}*E{r},2)", "m³  |  Roof Perimeter × 0.20 × 0.20")
    link_map["D.11"] = (f"G{r_pc}", pc_val)

    # ── 5. Roof Waterproofing, External Works & Openings ─────────────────────
    add_section("5. Waterproofing, External Works & Openings Schedules")
    ra_v = _sf(base.get("roof_slab_area"))
    rwp_val = round(ra_v * 1.20, 2)
    r_rwp = add_row("F.5", "Roof Waterproofing (+20% Upturns/Overlap)", f"={c_RA}", "", "", 1.20, f"=ROUND(C{r}*F{r},2)", "m²  |  Roof Area × 1.20")
    link_map["F.5"] = (f"G{r_rwp}", rwp_val)

    plot_v = _sf(base.get("plot_area"))
    il_val = round(max(plot_v - gfa_v, 0.0), 2)
    r_il = add_row("G.11", "Interlock Paving (External Yard)", f"={c_PLOT}", f"={c_GFA}", "", 1, f"=ROUND(MAX(0,C{r}-D{r}),2)", "m²  |  Plot Area − GF Area")
    link_map["G.11"] = (f"G{r_il}", il_val)

    comp_v = _sf(base.get("compound_length"))
    r_cmp = add_row("G.12", "Compound / Boundary Wall", f"={c_COMP}", "", "", 1, f"=ROUND(C{r},2)", "m  |  Site Perimeter Length")
    link_map["G.12"] = (f"G{r_cmp}", round(comp_v, 2))

    # H.1 Doors
    openings_raw = (project_meta.get("confirmed_auto_data") or {}).get("openings") or {}
    doors_raw = openings_raw.get("doors") or []
    if doors_raw and openings_raw.get("user_override_door_count") is None:
        start_d = r
        d_tot = 0
        for idx, d in enumerate(doors_raw, 1):
            mk = str(d.get("mark") or d.get("type") or f"D{idx}").strip()
            if mk.upper().startswith("A"):
                continue
            dw = _sf(d.get("width_m") or d.get("width") or (_sf(d.get("width_mm")) / 1000.0))
            dh = _sf(d.get("height_m") or d.get("height") or (_sf(d.get("height_mm")) / 1000.0))
            if dw > 25:
                dw /= 1000.0
            if dh > 25:
                dh /= 1000.0
            cnt = int(_sf(d.get("count_in_plans") or d.get("count") or d.get("qty") or 1))
            d_tot += cnt
            add_row("H.1", f"Door {mk}", round(dw, 2), "", round(dh, 2), cnt, f"=F{r}", "Nr  |  Schedule Count", num_fmt="#,##0")
        if r > start_d:
            r_dt = add_row("H.1", "SUBTOTAL — Total Doors", "", "", "", "", f"=SUM(G{start_d}:G{r-1})", "Nr  |  SUM of Door Marks", is_subtotal=True, num_fmt="#,##0")
            link_map["H.1"] = (f"G{r_dt}", float(d_tot))

    # H.2 Windows
    win_sched = base.get("windows_schedule") or []
    if win_sched:
        start_w = r
        w_tot = 0.0
        for idx, w in enumerate(win_sched, 1):
            mk = w.get("mark") or (f"Override" if w.get("_is_area_override") else f"W{idx}")
            ww, wh, cnt = _sf(w.get("width_m")), _sf(w.get("height_m")), int(_sf(w.get("count"), 1))
            w_tot += ww * wh * cnt
            add_row("H.2", f"Window / Glazing {mk}", round(ww, 2), "", round(wh, 2), cnt, f"=ROUND(C{r}*E{r}*F{r},2)", "m²  |  Width × Height × No.")
        r_wt = add_row("H.2", "SUBTOTAL — Total Window / Glazing Area", "", "", "", "", f"=ROUND(SUM(G{start_w}:G{r-1}),2)", "m²  |  SUM of Window Marks", is_subtotal=True)
        link_map["H.2"] = (f"G{r_wt}", round(w_tot, 2))

    # G.2 External Plaster & G.4 External Finishes: MAX(0, Ext_Perim * (Villa_H + 1.2) - Windows)
    vh_v = _sf(base.get("total_villa_height"))
    win_v = _sf(link_map["H.2"][1]) if "H.2" in link_map else 0.0
    win_ref = f"G{r_wt}" if "H.2" in link_map else "0"
    ep_val = round(max(0.0, per_v * (vh_v + 1.2) - win_v), 2)
    r_ep = add_row("G.2", "External Plaster (Gross Facade − Windows)", f"={c_PER}", "", f"={c_VH}+1.2", 1, f"=ROUND(MAX(0,(C{r}*E{r})-{win_ref}),2)", "m²  |  Perimeter × (H + 1.2) − Windows")
    link_map["G.2"] = (f"G{r_ep}", ep_val)
    link_map["G.4"] = (f"G{r_ep}", ep_val)

    ws.freeze_panes = "A5"
    return link_map


def export_boq_to_excel(df: pd.DataFrame, project_name: str,
                        currency: str = "AED", project_meta: dict = None) -> bytes:
    """
    Build a styled Tender-Grade BOQ workbook with:
      - Sheet 1: 'BOQ' (Summary BOQ with cross-sheet links to 'Calculation Backup' + live '=E*F' totals)
      - Sheet 2: 'Calculation Backup' (Element-by-element Dim Sheet with live Excel formulas)
      - Sheet 3+: 'Windows Schedule' & 'Doors Schedule' (with live '=C*D*E' & '=SUM' formulas)
    """
    priced = True

    cols       = ["#", "Description (English)", "البيان", "Unit", "Quantity",
                  "Unit Price", "Total"]
    headers    = ["#", "Description (English)", "البيان", "Unit", "Quantity",
                  f"Unit Price ({currency})", f"Total ({currency})"]
    col_widths = [8, 42, 30, 8, 14, 16, 18]

    ncol     = len(cols)
    last_col = get_column_letter(ncol)

    wb = Workbook()

    # ── Sheet 1: BOQ (created first so it remains the active/first tab) ──────
    ws = wb.active
    ws.title = "BOQ"

    # Build Sheet 2 ('Calculation Backup') BEFORE filling Sheet 1 so Sheet 1
    # can link each BOQ Quantity directly via live cross-sheet Excel formulas!
    link_map: dict[str, tuple[str, float]] = {}
    if project_meta:
        try:
            link_map = _build_calculation_backup_sheet(wb, project_name, project_meta)
        except Exception as bk_err:
            print(f"[exporter] Calculation Backup sheet warning: {bk_err}")
            link_map = {}

    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # Title
    ws.merge_cells(f"A1:{last_col}1")
    ws["A1"] = f"Bill of Quantities — {project_name}"
    ws["A1"].font      = Font(bold=True, size=16, color="1A3C5E", name="Calibri")
    ws["A1"].alignment = CENTER
    ws.row_dimensions[1].height = 30

    # Date
    ws.merge_cells(f"A2:{last_col}2")
    ws["A2"] = f"Date: {date.today().strftime('%d %B %Y')}"
    ws["A2"].font      = Font(italic=True, size=11, color="666666", name="Calibri")
    ws["A2"].alignment = CENTER
    ws.row_dimensions[3].height = 8

    # Column headers
    for c, h in enumerate(headers, 1):
        cell = ws.cell(row=4, column=c, value=h)
        cell.fill, cell.font, cell.alignment, cell.border = HEADER_FILL, HEADER_FONT, CENTER, BORDER
    ws.row_dimensions[4].height = 22

    money_cols = {6, 7} if priced else set()
    qty_col    = 5
    row_idx    = 5
    alt        = False

    for r in df.to_dict("records"):
        is_header = bool(r.get("_is_header", False))
        ws.row_dimensions[row_idx].height = 18

        if is_header:
            ws.merge_cells(f"A{row_idx}:{last_col}{row_idx}")
            title = str(r.get("Description (English)", "")).replace("▌ ", "")
            cell = ws.cell(row=row_idx, column=1, value=title)
            cell.fill, cell.font, cell.alignment, cell.border = SECTION_FILL, WHITE_FONT, LEFT, BORDER
            alt = False
        else:
            fill = ALT_FILL if alt else WHITE_FILL
            nrm_code = str(r.get("#") or "").strip()
            for c, key in enumerate(cols, 1):
                if key == "Unit Price":
                    val = float(r.get("Unit Price") or 0.0)
                elif key == "Total":
                    # Live Excel formula: Quantity (Col E) * Unit Price (Col F)
                    val = f"=E{row_idx}*F{row_idx}"
                elif key == "Quantity":
                    raw_qty = _sf(r.get("Quantity"), 0.0)
                    # Link directly to Calculation Backup cell when values match (preserves manual Step 6 edits!)
                    if nrm_code in link_map:
                        bk_ref, bk_val = link_map[nrm_code]
                        if abs(raw_qty - bk_val) <= 0.15:
                            val = f"='Calculation Backup'!{bk_ref}"
                        else:
                            val = raw_qty
                    else:
                        val = raw_qty
                elif key == "البيان":
                    val = r.get("البيان") or r.get("الوصف") or ""
                else:
                    val = r.get(key, "")

                cell = ws.cell(row=row_idx, column=c, value=val)
                cell.fill, cell.font, cell.border = fill, BODY_FONT, BORDER
                if c == qty_col or c in money_cols:
                    cell.alignment = RIGHT
                    cell.number_format = "#,##0.00"
                elif c == 3:
                    cell.alignment = RIGHT
                elif c in (1, 4):
                    cell.alignment = CENTER
                else:
                    cell.alignment = LEFT
            alt = not alt
        row_idx += 1

    # Grand total row
    if priced:
        ws.merge_cells(f"A{row_idx}:{get_column_letter(ncol-1)}{row_idx}")
        lbl = ws.cell(row=row_idx, column=1, value=f"GRAND TOTAL ({currency})")
        lbl.fill, lbl.font, lbl.alignment, lbl.border = TOTAL_FILL, TOTAL_FONT, RIGHT, BORDER
        tot = ws.cell(row=row_idx, column=ncol, value=f"=SUM(G5:G{row_idx-1})")
        tot.fill, tot.font, tot.alignment, tot.border = TOTAL_FILL, TOTAL_FONT, RIGHT, BORDER
        tot.number_format = "#,##0.00"
        ws.row_dimensions[row_idx].height = 24

    ws.freeze_panes = "A5"

    # ── Doors and Windows Schedules (with live Excel formulas!) ──────────────
    if project_meta:
        openings = project_meta.get("confirmed_auto_data", {}).get("openings", {})
        doors = openings.get("doors", [])
        windows = openings.get("windows", [])

        def write_schedule(sheet_title, items):
            ws_sched = wb.create_sheet(sheet_title)

            ws_sched.merge_cells("A1:F1")
            ws_sched["A1"] = f"{sheet_title} — {project_name}"
            ws_sched["A1"].font = Font(bold=True, size=14, color="1A3C5E", name="Calibri")
            ws_sched["A1"].alignment = CENTER
            ws_sched.row_dimensions[1].height = 28

            sched_headers = ["#", "Mark", "Width (m)", "Height (m)", "Count", "Total Area (m²)"]
            sched_widths = [8, 20, 15, 15, 12, 18]
            for i, w in enumerate(sched_widths, 1):
                ws_sched.column_dimensions[get_column_letter(i)].width = w

            for c, h in enumerate(sched_headers, 1):
                cell = ws_sched.cell(row=3, column=c, value=h)
                cell.fill, cell.font, cell.alignment, cell.border = HEADER_FILL, HEADER_FONT, CENTER, BORDER
            ws_sched.row_dimensions[3].height = 22

            s_row = 4
            for idx, item in enumerate(items, 1):
                mark = item.get("mark") or f"Type {idx}"
                width = item.get("width_m") or item.get("width") or item.get("width_mm") or 0.0
                height = item.get("height_m") or item.get("height") or item.get("height_mm") or 0.0
                count = item.get("count_in_plans") or item.get("count") or 0

                try:
                    w_val = float(str(width).strip() or 0)
                    h_val = float(str(height).strip() or 0)
                    if w_val > 25:
                        w_val /= 1000.0
                    if h_val > 25:
                        h_val /= 1000.0
                    c_val = int(float(str(count).strip() or 0))
                except Exception:
                    w_val, h_val, c_val = 0.0, 0.0, 0

                ws_sched.cell(row=s_row, column=1, value=idx).alignment = CENTER
                ws_sched.cell(row=s_row, column=2, value=mark).alignment = CENTER
                c_w = ws_sched.cell(row=s_row, column=3, value=round(w_val, 3))
                c_w.alignment = CENTER
                c_w.number_format = "0.00"
                c_h = ws_sched.cell(row=s_row, column=4, value=round(h_val, 3))
                c_h.alignment = CENTER
                c_h.number_format = "0.00"
                ws_sched.cell(row=s_row, column=5, value=c_val).alignment = CENTER
                # Live Excel formula: Width * Height * Count
                c_area = ws_sched.cell(row=s_row, column=6, value=f"=ROUND(C{s_row}*D{s_row}*E{s_row},2)")
                c_area.alignment = RIGHT
                c_area.number_format = "#,##0.00"

                for c in range(1, 7):
                    ws_sched.cell(row=s_row, column=c).border = BORDER

                s_row += 1

            ws_sched.merge_cells(f"A{s_row}:D{s_row}")
            ws_sched.cell(row=s_row, column=1, value="GRAND TOTAL").alignment = RIGHT
            ws_sched.cell(row=s_row, column=1).font = TOTAL_FONT
            ws_sched.cell(row=s_row, column=1).fill = TOTAL_FILL
            for c in range(1, 5):
                ws_sched.cell(row=s_row, column=c).border = BORDER
                ws_sched.cell(row=s_row, column=c).fill = TOTAL_FILL

            c_cnt_tot = ws_sched.cell(row=s_row, column=5, value=f"=SUM(E4:E{s_row-1})" if s_row > 4 else 0)
            c_cnt_tot.alignment = CENTER
            c_cnt_tot.font = TOTAL_FONT
            c_cnt_tot.fill = TOTAL_FILL
            c_cnt_tot.border = BORDER

            c_area_tot = ws_sched.cell(row=s_row, column=6, value=f"=ROUND(SUM(F4:F{s_row-1}),2)" if s_row > 4 else 0.0)
            c_area_tot.alignment = RIGHT
            c_area_tot.font = TOTAL_FONT
            c_area_tot.fill = TOTAL_FILL
            c_area_tot.border = BORDER
            c_area_tot.number_format = "#,##0.00"

            ws_sched.freeze_panes = "A4"

        if windows:
            write_schedule("Windows Schedule", windows)
        if doors:
            write_schedule("Doors Schedule", doors)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
