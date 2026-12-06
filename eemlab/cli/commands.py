from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from eemlab.chemometrics import parafac
from eemlab.io.json_files import write_json
from eemlab.reports import groups as group_reports
from eemlab.reports import quality
from eemlab.services import file_exchange, groups
from eemlab.services.laboratory import Laboratory
from eemlab.storage.project import ROLES, Project, Sample
from eemlab.visualization import spectra as plots


def main(args=None):
    parser = argparse.ArgumentParser(prog="python -m eemlab", description="Анализ спектров Cary Eclipse")
    parser.add_argument("--project", type=Path, default=Path("eem-project"))
    sub = parser.add_subparsers(dest="action")
    gui = sub.add_parser("gui", help="открыть десктопное приложение")
    gui.add_argument("folder", type=Path, nargs="?", help="необязательная папка с CSV для импорта")
    load = sub.add_parser("import", help="импортировать CSV")
    load.add_argument("source", type=Path)
    load.add_argument("--session")
    load.add_argument("--date")
    load.add_argument("--prep")
    load.add_argument("--code", help="код конкретной пробы")
    load.add_argument("--base", help="код исходной пробы")
    load.add_argument("--role", choices=sorted(ROLES), default="EXTERNAL_WATER")
    load.add_argument("--dilution", type=float, default=1.0)
    load.add_argument("--repeat", type=int, default=1)
    load.add_argument("--blank", type=int)
    load.add_argument("--absorbance", type=Path, help="оптическая плотность для одного CSV")
    export = sub.add_parser("report", help="сохранить таблицу контроля, при необходимости — PDF")
    export.add_argument("csv", type=Path)
    export.add_argument("--pdf", type=Path)
    export.add_argument("--xlsx", type=Path)
    compare = sub.add_parser("compare", help="сохранить сравнение двух замеров")
    compare.add_argument("first", type=int)
    compare.add_argument("second", type=int)
    compare.add_argument("output", type=Path)
    compare.add_argument("--log", action="store_true")
    fit = sub.add_parser("calibrate", help="построить калибровку по манифесту")
    fit.add_argument("manifest", type=Path)
    fit.add_argument("model", type=Path)
    approve = sub.add_parser("approve", help="допустить черновик калибровки в журнале")
    approve.add_argument("calibration_id", type=int)
    approve.add_argument("--author", required=True)
    analyze = sub.add_parser("analyze", help="оценить пробу по сохранённой калибровке")
    analyze.add_argument("model", type=Path)
    analyze.add_argument("id", type=int)
    analyze.add_argument("output", type=Path)
    analyze.add_argument("--matrices", type=Path)
    freeze = sub.add_parser("freeze", help="зафиксировать прогнозы для слепого теста")
    freeze.add_argument("model", type=Path)
    freeze.add_argument("codes", type=Path)
    freeze.add_argument("protocol", type=Path)
    score = sub.add_parser("score", help="сверить замороженные прогнозы с ключом")
    score.add_argument("protocol", type=Path)
    score.add_argument("key", type=Path)
    score.add_argument("output", type=Path)
    water = sub.add_parser("indices", help="сохранить спектральные индексы и максимумы зон")
    water.add_argument("output", type=Path)
    water.add_argument("ids", type=int, nargs="*")
    factor = sub.add_parser("parafac", help="разложить группу совместимых спектров")
    factor.add_argument("output", type=Path)
    factor.add_argument("ids", type=int, nargs="+")
    factor.add_argument("--rank", type=int, action="append", help="ранг; по умолчанию перебираются 2–7")
    factor.add_argument("--analysis-type", choices=("exploratory", "normalized"), default="exploratory")
    sub.add_parser("list", help="показать идентификаторы замеров")
    options = parser.parse_args(args)
    project = Project(options.project)
    try:
        if options.action == "import":
            sample = Sample(
                options.session,
                options.date,
                options.prep,
                options.role,
                options.dilution,
                options.repeat,
                options.code,
                options.base,
            )
            if options.source.is_dir():
                if options.absorbance:
                    raise ValueError("Спектр поглощения указывают для одного файла пробы")
                imported, errors = project.import_folder(options.source, sample, blank_id=options.blank)
                print(f"CSV в проекте из этого импорта: {len(imported)}; ошибок: {len(errors)}")
                for path, error in errors:
                    print(f"{path}: {error}", file=sys.stderr)
                return int(bool(errors))
            print(
                project.import_csv(options.source, sample, blank_id=options.blank, absorbance_path=options.absorbance)
            )
        elif options.action == "report":
            quality.export_csv(project, options.csv)
            if options.xlsx:
                quality.export_excel(project, options.xlsx)
            if options.pdf:
                quality.export_pdf(project, options.pdf)
        elif options.action == "compare":
            rows = [project.get(options.first, active_only=True), project.get(options.second, active_only=True)]
            first, second = rows
            plots.comparison_figure(
                project.load_processed(first),
                project.load_processed(second),
                (first["filename"], second["filename"]),
                logarithmic=options.log,
            ).savefig(options.output, dpi=145)
        elif options.action == "calibrate":
            result = file_exchange.fit(project, options.manifest, options.model)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif options.action == "analyze":
            result = file_exchange.analyze(project, options.model, options.id, options.output, options.matrices)
            print(result.get("refusal", str(options.output)))
            return int("refusal" in result)
        elif options.action == "approve":
            Laboratory(project).approve(options.calibration_id, options.author)
        elif options.action == "freeze":
            result = file_exchange.freeze(project, options.model, options.codes, options.protocol)
            print(f"Зафиксировано проб: {len(result)}")
        elif options.action == "score":
            result = file_exchange.score(project, options.protocol, options.key, options.output)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif options.action == "indices":
            rows = [project.get(i, active_only=True) for i in options.ids] if options.ids else project.records()
            group_reports.export_indices_csv(options.output, groups.index_table(project, rows))
        elif options.action == "parafac":
            if options.output.exists():
                raise FileExistsError(options.output)
            group = groups.prepare(
                project, [project.get(i, active_only=True) for i in options.ids], analysis_type=options.analysis_type
            )
            fitted = parafac.sweep(group, options.rank)
            write_json(options.output, parafac.report(group, fitted))
            print(f"Замеров: {len(group.ids)}; ранги: {', '.join(str(item.rank) for item in fitted)}")
        elif options.action == "list":
            for row in project.records():
                print(f"{row['id']:>3}  {row['filename']}")
        else:
            from eemlab.ui.main_window import launch

            if getattr(options, "folder", None):
                _, errors = project.import_folder(options.folder)
                for path, error in errors:
                    print(f"{path}: {error}", file=sys.stderr)
            return launch(project)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        project.close()
    return 0
