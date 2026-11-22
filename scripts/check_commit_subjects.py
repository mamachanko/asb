import re
import sys

SUBJECT = re.compile(
    r"(build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test)"
    r"(\([^()\s]+\))?!?: \S.*"
)

invalid = [
    line.rstrip("\n") for line in sys.stdin if not SUBJECT.fullmatch(line.rstrip("\n"))
]
if invalid:
    print(
        "Expected a Conventional Commit subject such as 'feat(cli): add diagnostics'.",
        file=sys.stderr,
    )
    for subject in invalid:
        print(f"  {subject!r}", file=sys.stderr)
    raise SystemExit(1)
