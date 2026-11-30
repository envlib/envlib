"""
Mutation runner for plan "The software for any licence, the commons open-only" (Step 4).

usage: python plans/licence/mutate.py plans/licence/mutants.json [name ...]

Each mutant is {"name", "edits": [{"file", "old", "new"}, ...], "tests": [pytest node ids]}. For each one:
1. the `envlib` package, the root conftest.py and pyproject.toml are copied into a fresh directory;
2. every edit is applied to the COPY (each old text must occur exactly once);
3. the named tests run from that copy, with PYTHONDONTWRITEBYTECODE=1 so no .pyc carries a mutant over;
4. the run checks that the copy is what was imported;
5. KILLED needs a FAILED or ERROR line naming one of the mutant's tests. A failure anywhere else (a collection
   error, an unrelated test) is reported as INCONCLUSIVE, not as a kill.

First, each distinct set of named tests runs once on an UNMUTATED copy, and must pass: a test that fails without
any mutant (a dead loopback proxy, a missing server) would otherwise count as a kill for every mutant naming it
(code review envlib-licence-code-1). Such a mutant is reported as BASELINE FAILED.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ENVLIB = Path(__file__).resolve().parents[2]
PY = ENVLIB / '.venv' / 'bin' / 'python'


def run(mutant, *, baseline=False):
    slug = ''.join(c if c.isalnum() else '-' for c in mutant['name'])[:40]
    work = Path(tempfile.mkdtemp(prefix=f'envlib-licence-mut-{slug}-'))
    try:
        shutil.copytree(ENVLIB / 'envlib', work / 'envlib', ignore=shutil.ignore_patterns('__pycache__'))
        for name in ('conftest.py', 'pyproject.toml'):
            shutil.copy(ENVLIB / name, work / name)
        for edit in [] if baseline else mutant['edits']:
            target = work / edit['file']
            text = target.read_text()
            n = text.count(edit['old'])
            if n != 1:
                return f'BAD MUTANT ({edit["file"]}: old text found {n} times)'
            target.write_text(text.replace(edit['old'], edit['new']))
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(work))
        check = subprocess.run(  # noqa: S603 - this repo's interpreter, a fixed command
            [str(PY), '-c', 'import envlib; print(envlib.__file__)'],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if not check.stdout.strip().startswith(str(work)):
            return f'SHADOWING FAILED (imported {check.stdout.strip()})'
        res = subprocess.run(  # noqa: S603 - this repo's interpreter, the mutant's own test ids
            [str(PY), '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '--no-cov', *mutant['tests']],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        lines = [line for line in res.stdout.splitlines() if line.strip()]
        bases = {t.split('[')[0] for t in mutant['tests']}
        named = [
            ln
            for ln in lines
            if ln.startswith(('FAILED ', 'ERROR ')) and any(ln.split()[1].startswith(b) for b in bases)
        ]
        if named:
            return f'KILLED  ({named[0][:160]})'
        if res.returncode != 0:
            return f'INCONCLUSIVE  ({(lines[-1:] or [""])[0][:160]})'
        return f'SURVIVED  ({(lines[-1:] or [""])[0][:160]})'
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    mutants = json.loads(Path(sys.argv[1]).read_text())
    only = set(sys.argv[2:])
    worst = 0
    baselines = {}
    for m in mutants:
        if only and m['name'] not in only:
            continue
        key = tuple(m['tests'])
        if key not in baselines:
            baselines[key] = run(m, baseline=True)
        if not baselines[key].startswith('SURVIVED'):  # unmutated, the named tests must pass
            verdict = 'BASELINE FAILED  (the named tests fail unmutated: ' + baselines[key].split('(', 1)[-1]
        else:
            verdict = run(m)
        print(f'{m["name"]:58s} {verdict}', flush=True)  # noqa: T201 - a command-line report
        if not verdict.startswith('KILLED'):
            worst = 1
    return worst


if __name__ == '__main__':
    sys.exit(main())
