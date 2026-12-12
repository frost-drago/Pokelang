"""Runs every program in examples/ and compares it with the rules sheet.

Each example is one "Terminal screen" from the language rules sheet:

    examples/NN_name.poke        the program, line for line as on the sheet
    examples/NN_name.expected    what the terminal must show
    examples/NN_name.input       what the user types for catch() (only where needed)
    examples/NN_name.note        why .expected differs from the sheet (only where it does)

Usage:
    python run_examples.py              run everything
    python run_examples.py 13 46        run only the examples whose name starts with 13 or 46
"""

import sys
from pathlib import Path

from interpreter import run_source

EXAMPLES_DIRECTORY = Path(__file__).with_name("examples")


def run_example(program_path):
    """Run one example. Returns (actual output lines, expected output lines)."""
    input_path = program_path.with_suffix(".input")
    waiting_input_lines = input_path.read_text(encoding="utf-8").splitlines() if input_path.exists() else []
    actual_output_lines = []

    def read_input_line():
        if not waiting_input_lines:
            raise EOFError
        return waiting_input_lines.pop(0)

    run_source(
        program_path.read_text(encoding="utf-8"),
        read_input_line=read_input_line,
        write_output_line=actual_output_lines.append,
    )
    expected_output_lines = program_path.with_suffix(".expected").read_text(encoding="utf-8").splitlines()
    return actual_output_lines, expected_output_lines


def main():
    name_prefixes = sys.argv[1:]
    program_paths = sorted(EXAMPLES_DIRECTORY.glob("*.poke"))
    if name_prefixes:
        program_paths = [path for path in program_paths if path.name.startswith(tuple(name_prefixes))]

    failed_count = 0
    for program_path in program_paths:
        actual_output_lines, expected_output_lines = run_example(program_path)
        if actual_output_lines == expected_output_lines:
            print(f"ok    {program_path.stem}")
            continue
        failed_count += 1
        print(f"FAIL  {program_path.stem}")
        print("      expected:")
        for line in expected_output_lines:
            print(f"        {line}")
        print("      actual:")
        for line in actual_output_lines:
            print(f"        {line}")

    passed_count = len(program_paths) - failed_count
    print(f"\n{passed_count} of {len(program_paths)} examples match the rules sheet")
    sys.exit(1 if failed_count else 0)


if __name__ == "__main__":
    main()
