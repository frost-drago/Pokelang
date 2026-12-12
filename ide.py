"""Browser IDE for the Pokemon-type language.

Instead of typing

    python interpreter.py program.poke
    python interpreter.py program.poke --verbose

run this once and work in the browser:

    python ide.py                     start the IDE and open it in the browser
    python ide.py --port 9000         use another port (default 8765)
    python ide.py --no-browser        do not open the browser automatically

The page (ide.html, next to this file) has an editor, upload / download of
.poke files, Run, a step-by-step trace, and a Verbose checkbox.

How it works:

    browser --POST /api/run--> this server --new process--> python ide.py --worker

Every Run starts a fresh Python process, so:
  * an edit to interpreter.py, semantic.py, ... is picked up on the next Run,
    without restarting the IDE;
  * a program that hangs is killed after a time limit and the IDE stays alive.

interpreter.py is used unchanged. The worker subclasses Interpreter and
overrides _execute, the one method every statement passes through, to record
"about to run the statement on line X" together with the variables at that
moment. The browser then replays those recorded steps one at a time.

catch(): the worker cannot wait for the keyboard. When a program asks for
more input than the browser has sent, the worker stops and answers
"needs_input"; the browser asks for one line and runs the program again with
that line added. A program always does the same thing for the same input, so
the user cannot tell it was run again.
"""

import json
import re
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROJECT_DIRECTORY = Path(__file__).resolve().parent
PAGE_PATH = PROJECT_DIRECTORY / "ide.html"
EXAMPLES_DIRECTORY = PROJECT_DIRECTORY / "examples"

DEFAULT_PORT = 8765
PORTS_TO_TRY = 20
MAXIMUM_REQUEST_BYTES = 2 * 1024 * 1024

# Limits that keep a runaway program from freezing the IDE.
MAXIMUM_STATEMENTS_PER_RUN = 5_000_000
MAXIMUM_TRACE_STEPS = 10_000
WORKER_TIME_LIMIT_SECONDS = 10      # the worker stops itself after this long
SERVER_KILL_AFTER_SECONDS = 20      # the server kills a worker that did not stop itself

ERROR_POSITION_PATTERN = re.compile(r"line (\d+), column (\d+)")


# ======================================================================
# worker: runs one program and prints the result as JSON
# ======================================================================

class InputNeeded(BaseException):
    """catch() was reached and the browser has not sent a line for it yet."""


class ExecutionStopped(BaseException):
    """The IDE stopped the program (too many statements, too slow, trace full)."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


class RunRecorder:
    """Collects everything one run produces: output lines and trace steps."""

    def __init__(self, is_tracing):
        self.is_tracing = is_tracing
        self.output_entries = []      # {"kind", "text", "step", "line"?}
        self.steps = []               # {"line", "column", "move_name", "move_depth", "variables"}
        self.latest_variables = []
        self.executed_statement_count = 0
        self.is_narrating = False
        self.move_name_stack = []
        self._deadline = time.monotonic() + WORKER_TIME_LIMIT_SECONDS

    def record_output(self, kind, text):
        entry = {"kind": kind, "text": text, "step": len(self.steps) - 1}
        position_match = ERROR_POSITION_PATTERN.search(text) if kind == "error" else None
        if position_match:
            entry["line"] = int(position_match.group(1))
            entry["column"] = int(position_match.group(2))
        self.output_entries.append(entry)

    def write_output_line(self, text=""):
        """Handed to the interpreter as write_output_line."""
        self.record_output("battle" if self.is_narrating else "output", str(text))

    def record_error_text(self, error_text):
        # PokeLexicalErrors puts several errors in one message, one per line.
        for error_line in error_text.splitlines() or [error_text]:
            self.record_output("error", error_line)

    def before_statement(self, interpreter, statement):
        self.executed_statement_count += 1
        if self.executed_statement_count > MAXIMUM_STATEMENTS_PER_RUN:
            raise ExecutionStopped(
                f"The IDE stopped the program after {MAXIMUM_STATEMENTS_PER_RUN:,} statements. "
                f"Is there a while_standing that never ends?")
        if self.executed_statement_count % 512 == 0 and time.monotonic() > self._deadline:
            raise ExecutionStopped(
                f"The IDE stopped the program after {WORKER_TIME_LIMIT_SECONDS} seconds. "
                f"Is there a while_standing that never ends?")
        if not self.is_tracing:
            return
        if len(self.steps) >= MAXIMUM_TRACE_STEPS:
            raise ExecutionStopped(
                f"The trace stops here: it holds at most {MAXIMUM_TRACE_STEPS:,} steps. "
                f"Use Run to see the whole program.")
        self.latest_variables = snapshot_variables(interpreter)
        self.steps.append({
            "line": statement.position.line,
            "column": statement.position.column,
            "move_name": self.move_name_stack[-1] if self.move_name_stack else None,
            "move_depth": len(self.move_name_stack),
            "variables": self.latest_variables,
        })

    def after_statement(self, interpreter):
        if self.is_tracing:
            self.latest_variables = snapshot_variables(interpreter)


def snapshot_variables(interpreter):
    """Every name the current statement can see, outermost scope first."""
    import interpreter as poke_interpreter

    environments = []
    environment = interpreter._environment
    while environment is not None:
        environments.append(environment)
        environment = environment.parent_environment

    visible_names = {}
    for environment in reversed(environments):     # an inner name hides an outer one
        for name, variable_or_box in environment.names.items():
            try:
                visible_names[name] = describe_variable(poke_interpreter, name, variable_or_box)
            except Exception:
                visible_names[name] = {"name": name, "kind": "unknown"}
    return list(visible_names.values())


def describe_variable(poke_interpreter, name, variable_or_box):
    if isinstance(variable_or_box, poke_interpreter.Box):
        return {
            "name": name,
            "kind": "box",
            "datatype": variable_or_box.element_datatype,
            "elements": [
                {
                    "poke_types": list(element.poke_types or ()),
                    "value": poke_interpreter.format_raw_value(element.read()),
                }
                for element in variable_or_box.elements
            ],
        }
    return {
        "name": name,
        "kind": "variable",
        "datatype": variable_or_box.datatype,
        "poke_types": list(variable_or_box.poke_types or ()),
        "value": poke_interpreter.format_raw_value(variable_or_box.read()),
    }


def build_tracing_interpreter_class(poke_interpreter):
    """Interpreter from interpreter.py, plus hooks that report to a RunRecorder."""

    class TracingInterpreter(poke_interpreter.Interpreter):
        def __init__(self, recorder, read_input_line, verbose):
            super().__init__(read_input_line, recorder.write_output_line, verbose)
            self._recorder = recorder

        def _execute(self, statement):
            # A { } block is not a step of its own; the statements inside it are.
            is_block = type(statement).__name__ == "Block"
            if not is_block:
                self._recorder.before_statement(self, statement)
            super()._execute(statement)
            if not is_block:
                self._recorder.after_statement(self)

        def _call_move(self, move_call):
            self._recorder.move_name_stack.append(move_call.move_name)
            try:
                return super()._call_move(move_call)
            finally:
                self._recorder.move_name_stack.pop()

        def _narrate_battle(self, *arguments, **keyword_arguments):
            # Marks --verbose battle text so the page can show it differently.
            self._recorder.is_narrating = True
            try:
                super()._narrate_battle(*arguments, **keyword_arguments)
            finally:
                self._recorder.is_narrating = False

    return TracingInterpreter


def run_program(request):
    """The same pipeline as interpreter.run_source, with recording added."""
    source_text = request.get("source", "")
    verbose = bool(request.get("verbose", False))
    typed_input_lines = [str(line) for line in request.get("inputs", [])]
    recorder = RunRecorder(is_tracing=bool(request.get("trace", False)))

    def build_response(status, message=""):
        return {
            "status": status,           # finished | error | needs_input | stopped | crashed
            "message": message,
            "output": recorder.output_entries,
            "steps": recorder.steps,
            "final_variables": recorder.latest_variables,
            "statement_count": recorder.executed_statement_count,
        }

    try:
        import interpreter as poke_interpreter
    except ImportError as import_error:
        return build_response(
            "crashed",
            f"Could not load interpreter.py: {import_error}\n"
            f"ide.py must be in the same folder as interpreter.py, and lark must be installed "
            f"(pip install lark).")

    try:
        program = poke_interpreter.parse_source(source_text)
    except (poke_interpreter.PokeLexicalErrors, poke_interpreter.PokeSyntaxError) as front_end_failure:
        recorder.record_error_text(str(front_end_failure))
        return build_response("error")

    lexer_tokens, _lexical_errors = poke_interpreter.tokenize(source_text)
    semantic_errors = poke_interpreter.analyze(program, lexer_tokens)
    if semantic_errors:
        for semantic_error in semantic_errors:
            recorder.record_error_text(str(semantic_error))
        return build_response("error")

    next_input_index = 0

    def read_input_line():
        nonlocal next_input_index
        if next_input_index >= len(typed_input_lines):
            raise InputNeeded()
        typed_text = typed_input_lines[next_input_index]
        next_input_index += 1
        recorder.record_output("input", typed_text)     # echo, like a terminal would
        return typed_text

    tracing_interpreter_class = build_tracing_interpreter_class(poke_interpreter)
    tracing_interpreter = tracing_interpreter_class(recorder, read_input_line, verbose)
    sys.setrecursionlimit(max(sys.getrecursionlimit(), poke_interpreter.PYTHON_RECURSION_LIMIT))
    try:
        tracing_interpreter.run(program)
    except poke_interpreter.PokeRuntimeError as runtime_error:
        recorder.record_error_text(str(runtime_error))
        return build_response("error")
    except RecursionError:
        recorder.record_error_text("RUNTIME ERROR: the program is nested too deeply to run")
        return build_response("error")
    except InputNeeded:
        return build_response("needs_input")
    except ExecutionStopped as execution_stopped:
        return build_response("stopped", execution_stopped.reason)
    return build_response("finished")


def worker_main():
    """--worker: read one JSON request from stdin, write one JSON response to stdout."""
    response_stream = sys.stdout.buffer
    sys.stdout = sys.stderr       # a stray print() must not end up inside the JSON
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        response = run_program(request)
    except Exception:
        response = {
            "status": "crashed",
            "message": "The Python code of the interpreter crashed. This is a bug in the "
                       "interpreter, not in the .poke program:\n\n" + traceback.format_exc(),
            "output": [], "steps": [], "final_variables": [], "statement_count": 0,
        }
    response_stream.write(json.dumps(response).encode("utf-8"))
    response_stream.flush()


# ======================================================================
# server: serves the page and hands every Run to a fresh worker
# ======================================================================

def run_in_worker_process(request_bytes):
    """Returns the worker's JSON response as bytes."""
    def failure_response(status, message):
        return json.dumps({
            "status": status, "message": message,
            "output": [], "steps": [], "final_variables": [], "statement_count": 0,
        }).encode("utf-8")

    try:
        completed_worker = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--worker"],
            input=request_bytes,
            capture_output=True,
            timeout=SERVER_KILL_AFTER_SECONDS,
            cwd=str(PROJECT_DIRECTORY),
        )
    except subprocess.TimeoutExpired:
        return failure_response(
            "stopped",
            f"The IDE killed the program after {SERVER_KILL_AFTER_SECONDS} seconds without an answer.")

    try:
        json.loads(completed_worker.stdout.decode("utf-8"))
    except ValueError:
        error_text = completed_worker.stderr.decode("utf-8", errors="replace").strip()
        return failure_response(
            "crashed",
            "The interpreter process ended without a result "
            f"(exit code {completed_worker.returncode}).\n\n{error_text}")
    return completed_worker.stdout


def list_example_names():
    if not EXAMPLES_DIRECTORY.is_dir():
        return []
    return sorted(example_path.name for example_path in EXAMPLES_DIRECTORY.glob("*.poke"))


class IdeRequestHandler(BaseHTTPRequestHandler):
    def _send(self, status_code, content_type, body_bytes):
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body_bytes)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body_bytes)

    def _send_json(self, value, status_code=200):
        self._send(status_code, "application/json; charset=utf-8", json.dumps(value).encode("utf-8"))

    def do_GET(self):
        requested_url = urlparse(self.path)
        if requested_url.path in ("/", "/index.html", "/ide.html"):
            if not PAGE_PATH.is_file():
                self._send(500, "text/plain; charset=utf-8",
                           b"ide.html is missing. It must be in the same folder as ide.py.")
                return
            # Read on every request, so an edit to ide.html shows up on refresh.
            self._send(200, "text/html; charset=utf-8", PAGE_PATH.read_bytes())
        elif requested_url.path == "/api/examples":
            self._send_json({"examples": list_example_names()})
        elif requested_url.path == "/api/example":
            requested_name = parse_qs(requested_url.query).get("name", [""])[0]
            # Only names from the listing are served, never a path the browser made up.
            if requested_name not in list_example_names():
                self._send_json({"error": "no such example"}, 404)
                return
            example_text = (EXAMPLES_DIRECTORY / requested_name).read_text(encoding="utf-8")
            self._send_json({"name": requested_name, "source": example_text})
        else:
            self._send(404, "text/plain; charset=utf-8", b"not found")

    def do_POST(self):
        if urlparse(self.path).path != "/api/run":
            self._send(404, "text/plain; charset=utf-8", b"not found")
            return
        try:
            request_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            request_length = -1
        if not 0 <= request_length <= MAXIMUM_REQUEST_BYTES:
            self._send_json({"error": "request too large"}, 413)
            return
        request_bytes = self.rfile.read(request_length)
        self._send(200, "application/json; charset=utf-8", run_in_worker_process(request_bytes))

    def log_message(self, format_text, *arguments):
        pass    # keep the terminal quiet; errors still show in the page


def start_server(first_port):
    for port in range(first_port, first_port + PORTS_TO_TRY):
        try:
            # 127.0.0.1 only: the IDE runs code, so it is not offered to the network.
            return ThreadingHTTPServer(("127.0.0.1", port), IdeRequestHandler)
        except OSError:
            continue
    print(f"no free port between {first_port} and {first_port + PORTS_TO_TRY - 1}")
    sys.exit(1)


def main():
    arguments = sys.argv[1:]
    if arguments == ["--worker"]:
        worker_main()
        return

    should_open_browser = True
    first_port = DEFAULT_PORT
    argument_index = 0
    while argument_index < len(arguments):
        argument = arguments[argument_index]
        if argument == "--no-browser":
            should_open_browser = False
        elif argument == "--port" and argument_index + 1 < len(arguments) \
                and arguments[argument_index + 1].isdigit():
            argument_index += 1
            first_port = int(arguments[argument_index])
        else:
            print("usage: python ide.py [--port <number>] [--no-browser]")
            sys.exit(2)
        argument_index += 1

    server = start_server(first_port)
    address = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Pokemon-type language IDE running at {address}")
    print("Press Ctrl+C to stop.")
    if should_open_browser:
        threading.Timer(0.3, webbrowser.open, args=(address,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nIDE stopped")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
