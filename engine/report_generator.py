"""
Report generators:
1. Acrobat-native Annotated Preflight PDF (`_annotated.pdf`) — clicking comments in
   Adobe Acrobat Pro jumps directly to the exact defect coordinates on each page.
2. Interactive / Printable HTML Preflight Report (`_report.html`).
"""
from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

import fitz

from .pdf_analyzer import safe_save_pdf

SEVERITY_COLORS = {
    "error": (0.88, 0.17, 0.22),    # Red
    "warning": (0.95, 0.62, 0.08),  # Amber
    "info": (0.16, 0.52, 0.92),     # Blue
}
SEVERITY_LABELS = {
    "error": "ERREUR",
    "warning": "AVERTISSEMENT",
    "info": "INFO",
}


def create_annotated_pdf(
    input_path: str | Path,
    analysis: Dict[str, Any],
    output_path: Optional[str | Path] = None,
) -> Path:
    """Create a copy of the PDF annotated with PrintGuard Pro preflight comments."""
    src = Path(input_path)
    out = Path(output_path) if output_path else src.with_name(f"{src.stem}_preflight_annotated.pdf")
    doc = fitz.open(str(src))

    doc_note_offset_y = 14.0
    for issue in analysis.get("issues", []):
        sev = issue.get("severity", "info")
        color = SEVERITY_COLORS.get(sev, SEVERITY_COLORS["info"])
        label = SEVERITY_LABELS.get(sev, "INFO")
        page_num = issue.get("page")
        page_idx = (page_num - 1) if page_num and 1 <= page_num <= doc.page_count else 0
        page = doc[page_idx]

        bbox = issue.get("bbox_pt")
        title = f"PrintGuard Pro • {label} • {issue.get('category', '')}"
        content = f"[{issue.get('code', '')}] {issue.get('message', '')}"
        if issue.get("suggested_action"):
            content += f"\nCorrectif suggéré : {issue['suggested_action']}"

        if bbox and len(bbox) == 4:
            rect = fitz.Rect(bbox)
            if rect.width < 4 or rect.height < 4:
                rect = fitz.Rect(rect.x0 - 6, rect.y0 - 6, rect.x1 + 6, rect.y1 + 6)
            rect = rect & page.rect
            if not rect.is_empty:
                annot = page.add_rect_annot(rect)
                annot.set_colors(stroke=color)
                annot.set_border(width=1.8, dashes=[4, 2] if sev == "warning" else None)
                annot.set_info(title=title, content=content, subject=issue.get("category", "Preflight"))
                annot.update()
                continue

        # Fallback sticky note for page/doc-level issues without bbox
        max_y = max(40.0, page.rect.height - 24.0)
        col = int((doc_note_offset_y - 14.0) // max_y)
        y_pos = 14.0 + ((doc_note_offset_y - 14.0) % max_y)
        pt = fitz.Point(min(14.0 + col * 24.0, page.rect.width - 24.0), y_pos)
        doc_note_offset_y += 22.0
        annot = page.add_text_annot(pt, content, icon="Comment" if sev != "error" else "Help")
        annot.set_colors(stroke=color)
        annot.set_info(title=title, content=content, subject=issue.get("category", "Preflight"))
        annot.update()

    return safe_save_pdf(doc, src, out, garbage=3)


def create_html_report(analysis: Dict[str, Any], output_path: str | Path) -> Path:
    """Generate a self-contained HTML preflight report."""
    out = Path(output_path)
    doc_info = analysis.get("document", {})
    summary = analysis.get("summary", {})
    status = analysis.get("status", "UNKNOWN")
    profile_name = analysis.get("profile", {}).get("name", "")
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    status_badge = {
        "PASSED": ("#16a34a", "CONFORME"),
        "WARNING": ("#d97706", "AVERTISSEMENTS"),
        "FAILED": ("#dc2626", "NON CONFORME"),
    }.get(status, ("#64748b", status))

    issues_rows = []
    for iss in analysis.get("issues", []):
        sev = iss.get("severity", "info")
        badge_bg = {"error": "#dc2626", "warning": "#d97706", "info": "#2563eb"}.get(sev, "#64748b")
        page_str = str(iss.get("page") or "Doc")
        issues_rows.append(
            f"<tr>"
            f"<td><span class='badge' style='background:{badge_bg}'>{html.escape(SEVERITY_LABELS.get(sev, sev))}</span></td>"
            f"<td>{html.escape(page_str)}</td>"
            f"<td>{html.escape(str(iss.get('category', '')))}</td>"
            f"<td><code>{html.escape(str(iss.get('code', '')))}</code></td>"
            f"<td>{html.escape(str(iss.get('message', '')))}</td>"
            f"</tr>"
        )

    pages_rows = []
    for p in analysis.get("pages", []):
        trim = p["boxes_mm"]["TrimBox"]
        bleed = p["bleed_margins_mm"]
        tac = p["tac"]
        pages_rows.append(
            f"<tr>"
            f"<td>{p['page']}</td>"
            f"<td>{trim['width_mm']} × {trim['height_mm']} mm</td>"
            f"<td>G:{bleed['left']} D:{bleed['right']} H:{bleed['top']} B:{bleed['bottom']} mm</td>"
            f"<td>{', '.join(p['resources']['colorspaces']) or '—'}</td>"
            f"<td>{tac['max_tac_percent']}% (moy {tac['mean_tac_percent']}%)</td>"
            f"<td>{p['counts']['images']} img / {p['counts']['fonts']} pol.</td>"
            f"</tr>"
        )

    html_doc = f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<title>Rapport Prépresse — {html.escape(doc_info.get('file_name', 'PDF'))}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 32px; background: #0f172a; color: #e2e8f0; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 20px; margin-bottom: 20px; }}
  h1, h2 {{ margin-top: 0; }}
  .status {{ display: inline-block; padding: 6px 14px; border-radius: 999px; font-weight: 700; color: #fff; background: {status_badge[0]}; }}
  .grid {{ display: grid; grid-template-columns: repeat(4, minmax(140px, 1fr)); gap: 12px; margin-top: 16px; }}
  .metric {{ background: #0f172a; padding: 12px; border-radius: 8px; border: 1px solid #334155; }}
  .metric strong {{ display: block; font-size: 22px; margin-top: 4px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 13px; }}
  th, td {{ text-align: left; padding: 10px; border-bottom: 1px solid #334155; vertical-align: top; }}
  th {{ color: #94a3b8; font-weight: 600; }}
  .badge {{ color: #fff; padding: 2px 8px; border-radius: 6px; font-size: 11px; font-weight: 700; }}
  code {{ background: #0f172a; padding: 2px 6px; border-radius: 4px; color: #93c5fd; }}
  @media print {{ body {{ background: #fff; color: #111; }} .card {{ background: #fff; border-color: #cbd5e1; }} .metric {{ background: #f8fafc; }} }}
</style>
</head>
<body>
  <div class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;">
      <div>
        <h1>Rapport de Contrôle en Amont (PrintGuard Pro)</h1>
        <p style="color:#94a3b8;margin:4px 0;">Fichier : <strong>{html.escape(doc_info.get('file_name', ''))}</strong> · Profil : {html.escape(profile_name)} · Généré le {timestamp}</p>
      </div>
      <span class="status">{status_badge[1]}</span>
    </div>
    <div class="grid">
      <div class="metric">Pages<strong>{doc_info.get('page_count', 0)}</strong></div>
      <div class="metric">Erreurs critiques<strong style="color:#f87171">{summary.get('errors', 0)}</strong></div>
      <div class="metric">Avertissements<strong style="color:#fbbf24">{summary.get('warnings', 0)}</strong></div>
      <div class="metric">Tons directs<strong>{len(summary.get('spot_colors', []))}</strong></div>
    </div>
  </div>

  <div class="card">
    <h2>Anomalies détectées ({len(issues_rows)})</h2>
    <table>
      <thead><tr><th>Sévérité</th><th>Page</th><th>Catégorie</th><th>Code</th><th>Description</th></tr></thead>
      <tbody>{"".join(issues_rows) or "<tr><td colspan='5'>Aucune anomalie détectée.</td></tr>"}</tbody>
    </table>
  </div>

  <div class="card">
    <h2>Détail des pages</h2>
    <table>
      <thead><tr><th>Page</th><th>TrimBox</th><th>Fonds perdus</th><th>Espaces couleur</th><th>TAC max</th><th>Contenu</th></tr></thead>
      <tbody>{"".join(pages_rows)}</tbody>
    </table>
  </div>
</body>
</html>
"""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_doc, encoding="utf-8")
    return out
