"""Import evaluation figures and tables from the MobiSys FireNav manuscript.

Run python scripts/import-paper-results.py with the bundled PDF, or pass
--paper-dir .. to use the authors' manuscript directory. Requires PyMuPDF and Pillow.
"""

import argparse
import csv
import hashlib
import html
import json
import re
from itertools import pairwise
from pathlib import Path

import fitz
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
PAPER_URL = "static/pdfs/FireNav_MobiSys2027.pdf"
DATA = ROOT / "static/data/results"
FIGURES = [
    (6, 8, "main_physical_validity_4panel", "Physical validity of FireWorld",
     "Eight NIST/NRC compartment-fire tests compare temperature rise, light transmission and obscuration onset across open- and closed-door conditions. A separate PMMA panel test compares material-front progression under prescribed FDS wall temperatures.", [2]),
    (7, 9, "dynamic_fire_paired_bars", "How dynamic fire affects conventional navigation",
     "Across ObjectNav and PersonNav, dynamic fire reduces average success rate by 39.1% and SPL by 31.2%. The gray bars show hazard-free runs and the red hatched bars show the same planners under fire.", [5]),
    (8, 9, "fire_overall_heatmap", "FireNav across global and local planners",
     "GPT-4o with PointNav reaches the highest success rate on ObjectNav (57.0%) and PersonNav (58.5%). GPT-4o with FMM has the lowest severe hazard exposure rate on both tasks. Each cell shows ObjectNav on the left and PersonNav on the right.", [4]),
    (9, 10, "fire_ablation_combined", "Contributions of multimodal perception and risk-aware planning",
     "With FMM held fixed, multimodal perception improves success across all five global planners. Enabling risk-aware planning reduces average hazard exposure by 16.6% and severe hazard exposure rate by 63.7%, while SPL decreases from 0.220 to 0.182.", []),
    (10, 10, "environmental_factors_v6", "Scene scale, fire conditions and team size",
     "Success falls from 40.3% in small scenes to 31.3% in large scenes. In the team-size experiment, success rises from 33.0% with one agent to 42.5% with three, then falls to 40.25% with four.", []),
    (11, 11, "risk_awareness", "Risk-aware cooperative person search",
     "Two agents search for a person in the same dynamic fire. The risk-blind team takes 99 steps through higher hazards. The risk-aware team takes a safer route and reaches the target in 115 steps.", []),
    (12, 11, "real_world_navigation_person", "Cooperative person search on physical robots",
     "Two Unitree Go2 robots search for a person. FireWorld supplies the simulated hazards and multimodal observations. The robots execute the planned motion and return their poses to the shared map.", [3]),
]
TABLES = [
    (1, 18, "FireWorld runtime efficiency", "Online latency covers joint observations from two agents at 640 × 480 pixels."),
    (2, 23, "Physical and empirical grounding", "How FireWorld represents the scene, evolves hazards, synthesizes sensor observations and validates its predictions."),
    (3, 23, "Online navigation runtime", "Mean runtime and standard deviation over 100 runs, in milliseconds. The team invokes the VLM only during global replanning."),
    (4, 23, "FireNav under dynamic fire", "Each metric reports ObjectNav and PersonNav separately. Bold and underlined entries mark the best and second-best results for each task."),
    (5, 24, "Hazard-free and dynamic-fire navigation", "The same conventional planners run under both conditions. The paper averages results over three random seeds, with a single seed for GPT-4o configurations (†). Bold and underlined entries mark the best and second-best results within each task and condition."),
]
GROUPS = [
    ("infrastructure", "RQ1", "FireWorld physical fidelity", "FireWorld uses fixed calibration parameters for all eight evaluation fires. Compare the model with experimental measurements and Fire Dynamics Simulator (FDS) predictions.", ["figure-6", "table-2", "table-1"]),
    ("overall", "RQ2–3", "Navigation performance", "Under the same dynamic fires, FireNav improves average success rate by 49.5% and SPL by 31.6% over conventional navigation. Average hazard exposure falls by 13.2% and severe hazard exposure rate by 11.2%.", ["figure-7", "table-5", "figure-8", "table-4"]),
    ("ablation", "RQ4", "Component ablations", "The ablations compare perception and planning on 200 matched episodes per setting. The local planner is FMM throughout.", ["figure-9", "figure-11"]),
    ("microbenchmark", "RQ5", "Robustness and team size", "Varying scene size, fire type, fire severity and team size shows how each affects task completion, path efficiency and exposure.", ["figure-10"]),
    ("physical", "RQ6", "Physical deployment", "A workstation runs perception and high-level planning. The robots run localization, trajectory tracking and low-level control onboard at approximately 10 Hz.", ["figure-12", "table-3"]),
]
METRICS = ["SR ↑", "SPL ↑", "DTG (m) ↓", "NS ↓", "AHE (%) ↓", "SHER (/10k) ↓"]
HEADERS = {
    1: ["Module", "Runtime", "Throughput"],
    2: ["Stage", "Grounding", "FireWorld realization"],
    3: ["Statistic", "Preprocessing (ms)", "Mapping (ms)", "Exploration planning (ms)", "VLM planning (ms)",
        "Visualization (ms)", "Communication (ms)", "Action completion (ms)"],
    4: ["Global planner", "Local planner"] + [f"{task} {metric}" for metric in METRICS for task in ("Obj.", "Per.")],
    5: ["Global planner", "Local planner"] + [f"{condition} {metric}" for condition in ("Hazard-free", "Dynamic fire") for metric in METRICS[:4]] + METRICS[4:],
}


def grid_rows(page, xs, ys):
    """Read the multiline text cells between known PDF column and row boundaries."""
    rows = []
    for top, bottom in pairwise(ys):
        row = []
        for left, right in pairwise(xs):
            cell = page.get_textbox(fitz.Rect(left, top, right, bottom))
            cell = re.sub(r"(?<=\w)-\n(?=[a-z])", "", cell)
            row.append(" ".join(cell.split()))
        rows.append(row)
    return rows


def planner_rows(page, number):
    # Numeric cells have a common baseline, including where a planner name has a superscript.
    clip = (48, 440, 560, 676) if number == 4 else (65, 195, 546, 646)
    words = sorted(page.get_text("words", clip=clip), key=lambda w: w[3])
    bold = [fitz.Rect(span["bbox"]) for block in page.get_text("dict", clip=clip)["blocks"]
            for line in block.get("lines", []) for span in line["spans"]
            if span["flags"] & fitz.TEXT_FONT_BOLD and span["text"].strip()]
    underlines = [drawing["rect"] for drawing in page.get_drawings()
                  if 0 < drawing["rect"].width < 60 and drawing["rect"].height == 0]
    rows = []
    for word in words:
        if not rows or word[3] - rows[-1][0][3] > 2:
            rows.append([])
        rows[-1].append(word)
    plain, markup = [], []
    for row in rows:
        plain_row, html_row = [], []
        for x0, y0, x1, y1, word, *_ in sorted(row, key=lambda w: w[0]):
            value = word.replace("∗", "*")
            plain_row.append(value)
            formatted = html.escape(value).replace("†", "<sup>†</sup>")
            center = fitz.Point((x0 + x1) / 2, (y0 + y1) / 2)
            if any(center in box for box in bold):
                formatted = f"<strong>{formatted}</strong>"
            elif any(box.x0 < center.x < box.x1 and abs(y1 - box.y0) < 1 for box in underlines):
                formatted = f"<u>{formatted}</u>"
            html_row.append(formatted)
        if len(row) != len(HEADERS[number]) and plain_row not in (["ObjectNav"], ["PersonNav"]):
            raise ValueError(f"Unexpected cells in Table {number}: {plain_row}")
        plain.append(plain_row)
        markup.append(html_row)
    return plain, markup


def table_html(document, number, page_number, title, note):
    page = document[page_number - 1]
    if f"Table {number}:" not in page.get_text():
        raise ValueError(f"Table {number} missing on page {page_number}")
    if number == 1:
        values = grid_rows(page, [54, 149, 244, 306], [148, 162, 173, 185])
    elif number == 2:
        values = grid_rows(page, [56, 155, 278, 558], [122, 134, 147, 171, 195, 220])
    elif number == 3:
        values = [line.split() for line in page.get_text(clip=(71, 314, 535, 339), sort=True).splitlines() if line.strip()]
    else:
        values, formatted = planner_rows(page, number)
    if number <= 3:
        formatted = [[html.escape(v) for v in row] for row in values]
    columns = HEADERS[number]
    data_rows = [row for row in values if len(row) != 1]
    if len(data_rows) != [3, 5, 2, 15, 30][number - 1] or any(len(row) != len(columns) or not all(row) for row in data_rows):
        raise ValueError(f"Incomplete extraction of Table {number}")

    csv_path = DATA / f"table-{number}.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        if number == 5:
            writer.writerow(["Task", *columns])
            for row in values:
                if len(row) == 1:
                    task = row[0]
                else:
                    writer.writerow([task, *row])
        else:
            writer.writerow(columns)
            writer.writerows(values)

    header = "<tr>" + "".join(f'<th scope="col">{html.escape(c)}</th>' for c in columns) + "</tr>"
    if number == 4:
        header = ('<tr><th scope="col" rowspan="2">Global planner</th><th scope="col" rowspan="2">Local planner</th>'
                  + "".join(f'<th scope="colgroup" colspan="2">{metric}</th>' for metric in METRICS)
                  + '</tr><tr>' + '<th scope="col">Obj.</th><th scope="col">Per.</th>' * 6 + '</tr>')
    elif number == 5:
        header = ('<tr><th scope="col" rowspan="2">Global planner</th><th scope="col" rowspan="2">Local planner</th>'
                  '<th scope="colgroup" colspan="4">Hazard-free</th><th scope="colgroup" colspan="4">Dynamic fire</th>'
                  '<th scope="colgroup" colspan="2">Safety under fire</th></tr><tr>'
                  + "".join(f'<th scope="col">{metric}</th>' for metric in METRICS[:4] + METRICS) + '</tr>')
    bodies = []
    current = []
    for row in formatted:
        if len(row) == 1:
            if current:
                bodies.append("<tbody>" + "\n".join(current) + "</tbody>")
            current = [f'<tr class="results-table-group"><th scope="rowgroup" colspan="{len(columns)}">{row[0]}</th></tr>']
        else:
            current.append(f'<tr><th scope="row">{row[0]}</th>' + "".join(f"<td>{v}</td>" for v in row[1:]) + "</tr>")
    bodies.append("<tbody>" + "\n".join(current) + "</tbody>")
    prose = " results-table-prose" if number == 2 else ""
    key = f"results-table-{number}"
    markup = f'''          <article class="results-table-card" id="{key}" aria-labelledby="{key}-title" tabindex="-1">
            <header class="results-table-heading"><span class="results-reference">Table {number}</span><h4 id="{key}-title">{title}</h4></header>
            <div class="results-table-body">
              <p id="{key}-note">{note}</p>
              <div class="results-table-actions"><span>Scroll horizontally to see all columns.</span><a href="static/data/results/{csv_path.name}" download>Download CSV &darr;</a><a href="{PAPER_URL}#page={page_number}" target="_blank" rel="noopener">View in paper &#8599;</a></div>
              <div class="results-table-scroll" role="region" aria-label="Table {number}: {title}" tabindex="0">
                <table class="results-data-table{prose}" aria-describedby="{key}-note">
                  <caption class="sr-only">Table {number}: {title}</caption>
                  <thead>{header}</thead>
                  {chr(10).join(bodies)}
                </table>
              </div>
            </div>
          </article>'''
    return markup, {"number": number, "title": title, "paper_page": page_number, "rows": len(data_rows), "columns": len(columns), "csv": csv_path.name}


def figure_html(document, number, page_number, name, title, description, references):
    # TeX embeds each source figure as a complete PDF form. A one-form page retains
    # the original vector graphics, fonts and image resolution independently of the paper layout.
    forms = [(xref, fitz.Rect(box)) for xref, _, parent, box in document[page_number - 1].get_xobjects()
             if not parent and document.xref_get_key(xref, "PTEX.FileName")[1].endswith(f"/{name}.pdf")]
    (xref, box), = forms
    page = document.new_page(width=box.width, height=box.height)
    document.xref_set_key(page.xref, "Resources", f"<< /XObject << /Figure {xref} 0 R >> >>")
    stream = document.get_new_xref()
    document.update_object(stream, "<<>>")
    document.update_stream(stream, b"q /Figure Do Q")
    page.set_contents(stream)
    path = ROOT / f"static/pdfs/results/{name}.pdf"
    with fitz.open() as single:
        single.insert_pdf(document, from_page=page.number, to_page=page.number)
        single.save(path, garbage=4, deflate=True, no_new_id=True)
        scale = 3000 / box.width
        pix = single[0].get_pixmap(matrix=fitz.Matrix(scale, scale))
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        image.save(ROOT / f"static/images/results/{name}.webp", lossless=True, method=6)
        width, height = image.size
    links = "".join(f'<a href="#results-table-{n}">Table {n} &darr;</a>' for n in references)
    if number == 6:
        links += f'<a href="{PAPER_URL}#page=19" target="_blank" rel="noopener">Fig. 15 · Temperature &#8599;</a>'
        links += f'<a href="{PAPER_URL}#page=20" target="_blank" rel="noopener">Fig. 16 · Smoke &#8599;</a>'
    size_class = " results-figure-physical" if number in (6, 12) else ""
    markup = f'''            <figure class="results-figure{size_class}" id="results-figure-{number}" tabindex="-1">
              <div class="results-figure-heading"><span class="results-reference">Figure {number}</span><h4>{title}</h4></div>
              <button class="zoom-trigger" type="button" data-lightbox="static/images/results/{name}.webp" data-alt="{html.escape(description)}" aria-label="Enlarge Figure {number}: {html.escape(title)}">
                <img src="static/images/results/{name}.webp" width="{width}" height="{height}" alt="{html.escape(title)}" loading="lazy" decoding="async">
                <span aria-hidden="true">Expand &#8599;</span>
              </button>
              <figcaption><p>{description}</p><div class="results-figure-links">{links}<a href="static/pdfs/results/{name}.pdf" target="_blank" rel="noopener">Figure PDF &#8599;</a></div></figcaption>
            </figure>'''
    return markup, {"number": number, "paper_page": page_number, "source": name + ".pdf", "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "width": width, "height": height}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paper-dir", type=Path, help="Directory containing FireNav_Mobisys2027.pdf")
    args = parser.parse_args()
    paper = args.paper_dir / "FireNav_Mobisys2027.pdf" if args.paper_dir else ROOT / PAPER_URL
    metadata = {"paper": PAPER_URL, "paper_sha256": hashlib.sha256(paper.read_bytes()).hexdigest()}
    elements = {}
    with fitz.open(paper) as document:
        for kind, records, render in (("table", TABLES, table_html), ("figure", FIGURES, figure_html)):
            metadata[kind + "s"] = []
            for record in records:
                key = f"{kind}-{record[0]}"
                elements[key], info = render(document, *record)
                metadata[kind + "s"].append(info)
    (DATA / "sources.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8", newline="\n")
    index_links, panels = [], []
    for slug, rq, label, description, items in GROUPS:
        references = "".join(f'<a href="#results-{item}">{item.replace("figure-", "Fig. ").replace("table-", "Table ")}</a>' for item in items)
        index_links.append(f'''            <div class="results-index-group">
              <a class="results-index-topic" href="#results-{slug}"><span>{rq}</span>{label} <span aria-hidden="true">&darr;</span></a>
              <div class="results-index-references">{references}</div>
            </div>''')
        panels.append(f'''          <div class="results-group" id="results-{slug}" role="region" aria-labelledby="results-{slug}-title" tabindex="-1">
            <div class="results-group-heading"><div><span class="results-reference">{rq}</span><h3 id="results-{slug}-title">{label}</h3></div><p>{description}</p><a href="#results-index">Back to index &uarr;</a></div>
{chr(10).join(elements[item] for item in items)}
          </div>''')
    section = f'''    <section class="section section-results" id="results" aria-labelledby="results-title">
      <div class="shell">
        <div class="section-heading" data-reveal>
          <div><p class="section-kicker">Results</p><h2 id="results-title">Experimental Evaluation</h2></div>
          <p>Six research questions connect the physical fidelity of the fire model with navigation performance, hazard exposure and deployment on two robots.</p>
        </div>
        <nav class="results-index" id="results-index" aria-label="Index of experimental figures and tables" tabindex="-1">
{chr(10).join(index_links)}
        </nav>
        <div class="results-research">
{chr(10).join(panels)}
        </div>
      </div>
    </section>'''
    index_path = ROOT / "index.html"
    index = index_path.read_text(encoding="utf-8")
    updated, count = re.subn(r'    <section class="section section-results" id="results"[^>]*>.*?    </section>', lambda _: section, index, count=1, flags=re.S)
    if not count:
        raise ValueError("Missing results section in index.html")
    index_path.write_text(updated, encoding="utf-8", newline="\n")
    print(f"Imported {len(FIGURES)} figures and {len(TABLES)} tables from {paper.name}.")


if __name__ == "__main__":
    main()
