"""Command line entry point: terraform plan in, mermaid architecture diagram out."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .graph import Options, build_graph
from .flowchart import render_flowchart
from .mermaid import RenderOptions, render, render_markdown
from .plan import Plan, PlanError, load_plan_file


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="meraform",
        description="Generate a Mermaid architecture diagram from a Terraform plan (azurerm + azapi).",
    )
    p.add_argument("plan", help="plan JSON (terraform show -json tfplan), a binary plan file, or - for stdin")
    p.add_argument("-o", "--output", help="write to this file instead of stdout")
    p.add_argument("--markdown", action="store_true", help="wrap in a ```mermaid fence and add a legend")
    p.add_argument("--title", help="heading for --markdown output")
    p.add_argument("--config", help="JSON config file (subscription names, MG mapping, hide/show types, icons)")
    p.add_argument("--show-all", action="store_true", help="do not hide utility/noise resources")
    p.add_argument("--hide", action="append", default=[], metavar="TYPE", help="hide a resource type (repeatable)")
    p.add_argument("--collapse", type=int, default=5, metavar="N",
                   help="merge N+ sibling resources of the same type into one box (0 = off, default 5)")
    p.add_argument("--max-depth", type=int, default=0, metavar="N",
                   help="fold everything nested deeper than N levels into its ancestor (0 = unlimited)")
    p.add_argument("--no-actions", action="store_true", help="do not prefix labels with [+]/[~]/[-]/[-/+]/[ext]")
    p.add_argument("--no-edge-labels", action="store_true", help="omit edge labels (for older mermaid renderers)")
    p.add_argument("--format", choices=["flowchart", "architecture"], default="flowchart",
                   help="flowchart: nested subgraphs colored by action, clean layout (default); "
                        "architecture: mermaid architecture-beta with icons, weaker layout")
    p.add_argument("--direction", choices=["TB", "LR"], default="TB",
                   help="edge orientation: TB = top-to-bottom (default, lays out best), LR = left-to-right")
    p.add_argument("--edge-style", choices=["straight", "bent"], default="straight",
                   help="straight edges align their ends (default); bent (90°) edges don't, which can help "
                        "when many edges fan into one node")
    p.add_argument("--compat", action="store_true",
                   help="labels limited to letters/digits/_/space and word action markers (NEW/CHG/DEL/REPL/EXT) "
                        "so the diagram parses on mermaid 11.1-11.8 (older GitHub renderers)")
    p.add_argument("--group-edges", action="store_true",
                   help="attach edges to the border of a group (vnet, rg, …) instead of drawing a separate "
                        "icon for it inside the group; fewer icons, but mermaid's layout often degrades")
    p.add_argument("--no-types", action="store_true", help="omit the resource type after each name")
    p.add_argument("--icon-map", help="JSON file mapping resource type -> icon (e.g. 'azure:virtual-machine')")
    p.add_argument("--terraform-bin", default="terraform", help="terraform executable for binary plan files")
    p.add_argument("--chdir", help="working directory for 'terraform show' when given a binary plan")
    p.add_argument("-q", "--quiet", action="store_true", help="do not print warnings to stderr")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _load_json(path: str | None) -> dict:
    if not path:
        return {}
    return json.loads(Path(path).read_text())


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        data = load_plan_file(args.plan, args.terraform_bin, args.chdir)
    except (PlanError, OSError, json.JSONDecodeError) as e:
        print(f"meraform: {e}", file=sys.stderr)
        return 2
    cfg = _load_json(args.config)
    icon_map = {**(cfg.get("icons") or {}), **_load_json(args.icon_map)}
    opts = Options(
        show_all=args.show_all,
        collapse=args.collapse,
        max_depth=args.max_depth,
        subscriptions=cfg.get("subscriptions") or {},
        management_groups=cfg.get("management_groups") or {},
        hide_types=set(cfg.get("hide_types") or []) | set(args.hide),
        show_types=set(cfg.get("show_types") or []),
    )
    graph = build_graph(Plan(data), opts)
    ropts = RenderOptions(
        actions=not args.no_actions,
        edge_labels=not args.no_edge_labels,
        types=not args.no_types,
        icon_map=icon_map,
        direction=args.direction,
        group_edges=args.group_edges,
        compat=args.compat,
        edge_style=args.edge_style,
        format=args.format,
    )
    if args.markdown:
        text = render_markdown(graph, ropts, args.title)
    elif args.format == "flowchart":
        text = render_flowchart(graph, ropts)
    else:
        text = render(graph, ropts)
    if args.output:
        Path(args.output).write_text(text)
    else:
        sys.stdout.write(text)
    if not args.quiet:
        for w in graph.warnings:
            print(f"meraform: warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
