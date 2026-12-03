#!/usr/bin/env python3
"""Coordinate reviewed local Factory tasks without granting remote side effects."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime.local import coordination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('create', 'revise', 'status', 'run', 'acceptance-request', 'observe-git'):
        sub = commands.add_parser(name)
        sub.add_argument('directory', type=Path)
        if name in {'create', 'revise'}:
            sub.add_argument('--request', type=Path, required=True)
            sub.add_argument('--plan', type=Path, required=name == 'create')
        if name == 'revise':
            sub.add_argument('--confirmation', type=Path, required=True)
            sub.add_argument('--quote', required=True)
            sub.add_argument('--reason', required=True)
        if name in {'run', 'observe-git'}:
            sub.add_argument('--repository', required=True)
        if name == 'run':
            sub.add_argument('--through', choices=coordination.THROUGH, required=True)
            sub.add_argument('--model', required=True)
            sub.add_argument('--timeout', type=int, default=1800)
        if name == 'observe-git':
            sub.add_argument('--target-ref', required=True)
        if name == 'status':
            sub.add_argument('--evidence', type=Path)
    args = parser.parse_args(argv)
    directory = args.directory.absolute()
    try:
        if args.command == 'create':
            result = coordination.create(directory, args.request.absolute(), args.plan.absolute())
        elif args.command == 'revise':
            result = coordination.revise(directory, args.request.absolute(), args.confirmation.absolute(),
                                         args.quote, args.reason, args.plan.absolute() if args.plan else None)
        elif args.command == 'run':
            result = coordination.run_child(directory, args.repository, args.through, timeout=args.timeout, model=args.model)
        elif args.command == 'observe-git':
            result = coordination.observe_git(directory, args.repository, args.target_ref)
        elif args.command == 'acceptance-request':
            result = coordination.acceptance_request(directory)
        else:
            result = coordination.status(directory, args.evidence.absolute() if args.evidence else None)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result.get('child_exit_code', 0) if args.command == 'run' else 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print('Factory 协作被阻断：' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
