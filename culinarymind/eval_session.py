"""Evaluation entry point: JSON-line protocol used by the KUMA Java session.

stdin  : {"id": "1", "input": "text", "otlp": {...}}   (one per line)
stdout : {"id": "1", "output": "text", "telemetry_export_ok": false}
stderr : diagnostics only. EOF on stdin ends the session.
Run:  python -m culinarymind.eval_session --eval-session"""
import json, sys
from .chat import ChatSession

def serve(stdin=None, stdout=None, stderr=None, session=None):
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    session = session or ChatSession()          # created ONCE; memory persists across Inputs
    for line in stdin:
        line = line.strip()
        if not line: continue
        try:
            req = json.loads(line); text = req["input"]; rid = req["id"]
        except (ValueError, KeyError, TypeError) as e:
            print(f"bad request: {e}", file=stderr); return 2
        try: out = session.ask(text)
        except Exception as e:                  # never crash the session on one bad Input
            print(f"agent error: {e!r}", file=stderr); out = "Sorry, something went wrong handling that request."
        # Python does not export OTel spans, so we honestly report telemetry as not exported.
        stdout.write(json.dumps({"id": rid, "output": out, "telemetry_export_ok": False}) + "\n"); stdout.flush()
    return 0

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--eval-session" not in argv:
        print("usage: python -m culinarymind.eval_session --eval-session", file=sys.stderr); return 2
    return serve()

if __name__ == "__main__": sys.exit(main())
