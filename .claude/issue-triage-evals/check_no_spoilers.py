#!/usr/bin/env python3
import json
import re
import sys
from pathlib import Path

EVALS = Path(__file__).resolve().parent
PROJECT_FILE = EVALS.parent / 'issue-triage.md'


def case_numbers():
    fixtures = EVALS.glob('fixtures/issue-*.json')
    numbers = {int(n) for p in fixtures for n in re.findall(r'\d+', p.stem)}
    for case in json.loads((EVALS / 'evals.json').read_text())['evals']:
        text = ' '.join([case['expected_output'], *case['assertions']])
        numbers.update(int(n) for n in re.findall(r'#(\d+)', text))
    return numbers


def main(argv):
    project_file = Path(argv[0]) if argv else PROJECT_FILE
    numbers = case_numbers()
    pattern = re.compile(r'(?<![A-Za-z0-9.:#-])#?(\d+)\b(?![.:]\d)')
    hits = []
    for n, line in enumerate(project_file.read_text().splitlines(), 1):
        for m in pattern.finditer(line):
            if int(m.group(1)) in numbers:
                hits.append((n, m.group(0)))
    for line_no, number in hits:
        print(f'{project_file.name}:{line_no}: names eval case issue {number}')
    if hits:
        print(
            'The project file is read by every with_skill run, so naming an eval '
            'case there hands that run its answer.'
        )
    return 1 if hits else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
