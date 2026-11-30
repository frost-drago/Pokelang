"""LALR(1) parser for the Pokemon-type language.

Pipeline:
    source text --lexer.py--> tokens --Lark LALR(1)--> parse tree --AstBuilder--> AST

lexer.py is used unchanged. Lark only builds the LALR(1) table from
pokelang.lark and runs the shift/reduce driver; scanning stays in lexer.py.
The table is built with strict=True, so if the grammar ever gains a
shift/reduce or reduce/reduce conflict, building the parser fails instead
of Lark silently picking an action.

Usage:
    python parser.py program.poke              print the AST
    python parser.py program.poke --tree       print the raw parse tree too
    python parser.py --table table.csv         dump the LALR(1) ACTION/GOTO table
"""

import csv
import sys
from pathlib import Path

from lark import Lark, Token as LarkToken, Transformer, v_args
from lark.exceptions import UnexpectedToken, VisitError
from lark.lexer import Lexer as LarkLexer

from lexer import TokenKind, tokenize
from poke_ast import (
    BattleDefinition, BinaryOperation, Block, BoxDeclaration, CallStatement,
    CastCall, CatchCall, CountCall, CryStatement, DepositStatement,
    EncounterBranch, EncounterStatement, GrindBoxStatement, GrindRangeStatement,
    Literal, MoveCall, MoveDefinition, Parameter, PassTurnStatement, PokeType,
    Program, RecallStatement, RunAwayStatement, SameTypeCall, SourcePosition,
    TeraStatement, UnaryOperation, VariableDeclaration, VariableReference,
    WhileStandingStatement, WithdrawCall, AssignmentStatement, format_ast,
)

GRAMMAR_PATH = Path(__file__).with_name("pokelang.lark")


# ----------------------------------------------------------------------
# lexer.py tokens -> grammar terminal names
# ----------------------------------------------------------------------

# Token kinds whose terminal name is just the kind's name.
KINDS_NAMED_BY_KIND = frozenset({
    TokenKind.IDENTIFIER, TokenKind.INT_LITERAL, TokenKind.FLOAT_LITERAL,
    TokenKind.CHAR_LITERAL, TokenKind.STRING_LITERAL, TokenKind.POKE_TYPE,
    TokenKind.DATATYPE, TokenKind.TYPE_OPERATOR,
})

# KEYWORD, OPERATOR and SYMBOL tokens are told apart by their lexeme.
LEXEME_TO_TERMINAL = {
    # keywords
    "move": "_MOVE", "recall": "_RECALL", "none": "NONE",
    "encounter": "_ENCOUNTER", "reencounter": "REENCOUNTER", "flee": "_FLEE",
    "while_standing": "_WHILE_STANDING", "grind": "_GRIND",
    "run_away": "_RUN_AWAY", "pass_turn": "_PASS_TURN",
    "Hit": "HIT", "Miss": "MISS", "cry": "_CRY", "catch": "_CATCH",
    "battle": "_BATTLE", "trade": "TRADE", "tera": "_TERA",
    "same_type": "_SAME_TYPE", "to_string": "TO_STRING", "to_int": "TO_INT",
    "to_float": "TO_FLOAT", "to": "_TO", "in": "_IN", "box": "_BOX",
    "deposit": "_DEPOSIT", "withdraw": "_WITHDRAW", "count": "_COUNT",
    # operators
    "=": "ASSIGN", "+=": "PLUS_ASSIGN", "-=": "MINUS_ASSIGN", "*=": "STAR_ASSIGN",
    "/=": "SLASH_ASSIGN", "%=": "PERCENT_ASSIGN",
    "==": "EQUAL", "!=": "NOT_EQUAL", "<": "LESS", "<=": "LESS_EQUAL",
    ">": "GREATER", ">=": "GREATER_EQUAL", "&&": "AND", "||": "OR", "!": "BANG",
    "+": "PLUS", "-": "MINUS", "*": "STAR", "/": "SLASH", "%": "PERCENT", "**": "POWER",
    # symbols
    "(": "_LEFT_PAREN", ")": "_RIGHT_PAREN", "{": "_LEFT_BRACE", "}": "_RIGHT_BRACE",
    "[": "_LEFT_BRACKET", "]": "_RIGHT_BRACKET", ",": "_COMMA", ";": "_SEMICOLON",
}

# How each terminal is shown in a syntax error ("expected ')' but got '/'").
TERMINAL_DISPLAY_NAMES = {
    terminal_name: f"'{lexeme}'" for lexeme, terminal_name in LEXEME_TO_TERMINAL.items()
}
TERMINAL_DISPLAY_NAMES.update({
    "IDENTIFIER": "a name",
    "INT_LITERAL": "an int literal",
    "FLOAT_LITERAL": "a float literal",
    "CHAR_LITERAL": "an unown literal",
    "STRING_LITERAL": "a string literal",
    "POKE_TYPE": "a Pokemon type",
    "DATATYPE": "a datatype",
    "TYPE_OPERATOR": "a type operator",
    "$END": "end of file",
})

# Past this many options, listing every expected token stops being helpful.
MAXIMUM_EXPECTED_TOKENS_LISTED = 5


class PokeToken(LarkToken):
    """A Lark token that also keeps the value lexer.py decoded (4, 4.0, escapes...)."""
    __slots__ = ("decoded_value",)


def terminal_name_for(lexer_token):
    if lexer_token.kind in KINDS_NAMED_BY_KIND:
        return lexer_token.kind.name
    return LEXEME_TO_TERMINAL[lexer_token.lexeme]


class LexerPyAdapter(LarkLexer):
    """Feeds the token list from lexer.py into Lark's LALR driver."""

    def __init__(self, lexer_configuration):
        pass

    def lex(self, lexer_tokens):
        for token_index, lexer_token in enumerate(lexer_tokens):
            if lexer_token.kind == TokenKind.END_OF_FILE:
                return  # Lark adds its own end marker ($END)
            lark_token = PokeToken(
                terminal_name_for(lexer_token),
                lexer_token.lexeme,
                start_pos=token_index,
                line=lexer_token.line,
                column=lexer_token.column,
                end_line=lexer_token.line,
                end_column=lexer_token.column + len(lexer_token.lexeme),
                end_pos=token_index + 1,
            )
            lark_token.decoded_value = lexer_token.value
            yield lark_token


# ----------------------------------------------------------------------
# parse tree -> AST
# ----------------------------------------------------------------------

def position_of_token(token):
    return SourcePosition(token.line, token.column)


def position_of_meta(meta):
    if getattr(meta, "empty", True):
        return SourcePosition(1, 1)  # only happens for an empty program
    return SourcePosition(meta.line, meta.column)


class _PendingEncounter:
    """Collects branches while encounter_prefix is reduced left to right.

    "encounter (a) S1 reencounter (b) S2 reencounter (c)" arrives as nested
    encounter_prefix nodes. Each reduction moves the waiting condition plus
    the body that followed it into `branches`, then waits for the next body.
    """

    def __init__(self, waiting_condition, waiting_position):
        self.branches = []
        self.waiting_condition = waiting_condition
        self.waiting_position = waiting_position
        self.position = waiting_position

    def close_waiting_branch(self, body):
        self.branches.append(EncounterBranch(self.waiting_condition, body, self.waiting_position))


class _GrindHeader:
    def __init__(self, header_kind, header_parts):
        self.header_kind = header_kind
        self.header_parts = header_parts


@v_args(meta=True)
class AstBuilder(Transformer):
    """Turns Lark's parse tree into poke_ast nodes. One method per grammar rule/alias."""

    # ---------- program structure ----------

    def program(self, meta, children):
        return Program(list(children), position_of_meta(meta))

    def move_definition(self, meta, children):
        return_type_token, name_token, parameters, body = children
        return MoveDefinition(
            return_type=str(return_type_token),
            name=str(name_token),
            parameters=parameters or [],
            body=body,
            position=position_of_meta(meta),
        )

    def parameter_list(self, meta, children):
        return list(children)

    def parameter(self, meta, children):
        datatype_token, name_token = children
        return Parameter(str(datatype_token), str(name_token), position_of_meta(meta))

    def battle_definition(self, meta, children):
        (body,) = children
        return BattleDefinition(body, position_of_meta(meta))

    def block(self, meta, children):
        return Block(list(children), position_of_meta(meta))

    # ---------- declarations ----------

    def poke_type(self, meta, children):
        primary_token, _slash_token, secondary_token = children
        secondary_type = str(secondary_token) if secondary_token is not None else None
        return PokeType(str(primary_token), secondary_type, position_of_meta(meta))

    def variable_declaration(self, meta, children):
        poke_type, datatype_token, name_token, _assign_token, initial_value = children
        return VariableDeclaration(
            poke_type=poke_type,
            datatype=str(datatype_token),
            name=str(name_token),
            initial_value=initial_value,
            position=position_of_meta(meta),
        )

    def box_declaration(self, meta, children):
        datatype_token, name_token, _assign_token, elements = children
        return BoxDeclaration(str(datatype_token), str(name_token), elements, position_of_meta(meta))

    def box_literal(self, meta, children):
        (element_list,) = children
        return element_list or []

    # ---------- simple statements ----------

    def assignment_statement(self, meta, children):
        target, operator_token, value = children
        return AssignmentStatement(target, str(operator_token), value, position_of_meta(meta))

    def assignment_target(self, meta, children):
        name_token, slot_index = children
        return VariableReference(str(name_token), slot_index, position_of_meta(meta))

    def call_statement(self, meta, children):
        (call,) = children
        return CallStatement(call, position_of_meta(meta))

    def cry_statement(self, meta, children):
        (value,) = children
        return CryStatement(value, position_of_meta(meta))

    def tera_statement(self, meta, children):
        name_token, poke_type_token = children
        return TeraStatement(str(name_token), str(poke_type_token), position_of_meta(meta))

    def deposit_statement(self, meta, children):
        box_name_token, value = children
        return DepositStatement(str(box_name_token), value, position_of_meta(meta))

    def run_away_statement(self, meta, children):
        return RunAwayStatement(position_of_meta(meta))

    def pass_turn_statement(self, meta, children):
        return PassTurnStatement(position_of_meta(meta))

    def recall_statement(self, meta, children):
        (value,) = children
        return RecallStatement(value, position_of_meta(meta))

    # ---------- encounter / reencounter / flee ----------

    def encounter_first_condition(self, meta, children):
        (condition,) = children
        return _PendingEncounter(condition, position_of_meta(meta))

    def encounter_next_condition(self, meta, children):
        pending_encounter, previous_body, reencounter_token, condition = children
        pending_encounter.close_waiting_branch(previous_body)
        pending_encounter.waiting_condition = condition
        pending_encounter.waiting_position = position_of_token(reencounter_token)
        return pending_encounter

    def encounter_without_flee(self, meta, children):
        pending_encounter, last_body = children
        pending_encounter.close_waiting_branch(last_body)
        return EncounterStatement(pending_encounter.branches, None, pending_encounter.position)

    def encounter_with_flee(self, meta, children):
        pending_encounter, last_body, flee_body = children
        pending_encounter.close_waiting_branch(last_body)
        return EncounterStatement(pending_encounter.branches, flee_body, pending_encounter.position)

    # ---------- loops ----------

    def while_standing_statement(self, meta, children):
        condition, body = children
        return WhileStandingStatement(condition, body, position_of_meta(meta))

    def grind_range_header(self, meta, children):
        poke_type, datatype_token, counter_token, _assign_token, start_value, end_value = children
        return _GrindHeader("range", (poke_type, str(datatype_token), str(counter_token), start_value, end_value))

    def grind_box_header(self, meta, children):
        datatype_token, member_token, box_token = children
        return _GrindHeader("box", (str(datatype_token), str(member_token), str(box_token)))

    def grind_statement(self, meta, children):
        grind_header, body = children
        if grind_header.header_kind == "range":
            poke_type, datatype, counter_name, start_value, end_value = grind_header.header_parts
            return GrindRangeStatement(
                counter_poke_type=poke_type,
                counter_datatype=datatype,
                counter_name=counter_name,
                start_value=start_value,
                end_value=end_value,
                body=body,
                position=position_of_meta(meta),
            )
        member_datatype, member_name, box_name = grind_header.header_parts
        return GrindBoxStatement(member_datatype, member_name, box_name, body, position_of_meta(meta))

    # ---------- expressions ----------

    def _fold_left_associative(self, children):
        """[a, op1, b, op2, c] -> ((a op1 b) op2 c)"""
        result = children[0]
        for operator_index in range(1, len(children), 2):
            operator_token = children[operator_index]
            right_operand = children[operator_index + 1]
            result = BinaryOperation(
                operator=str(operator_token),
                left_operand=result,
                right_operand=right_operand,
                position=result.position,
                operator_position=position_of_token(operator_token),
            )
        return result

    def logic_or(self, meta, children):
        return self._fold_left_associative(children)

    def logic_and(self, meta, children):
        return self._fold_left_associative(children)

    def comparison(self, meta, children):
        return self._fold_left_associative(children)

    def additive(self, meta, children):
        return self._fold_left_associative(children)

    def multiplicative(self, meta, children):
        return self._fold_left_associative(children)

    def unary_operation(self, meta, children):
        operator_token, operand = children
        return UnaryOperation(str(operator_token), operand, position_of_token(operator_token))

    def power_operation(self, meta, children):
        base, operator_token, exponent = children
        return BinaryOperation("**", base, exponent, base.position, position_of_token(operator_token))

    def literal(self, meta, children):
        (literal_token,) = children
        literal_kind = literal_token.type
        if literal_kind == "HIT":
            return Literal("bool", True, "Hit", position_of_token(literal_token))
        if literal_kind == "MISS":
            return Literal("bool", False, "Miss", position_of_token(literal_token))
        literal_datatype = {
            "INT_LITERAL": "int",
            "FLOAT_LITERAL": "float",
            "CHAR_LITERAL": "unown",
            "STRING_LITERAL": "string",
        }[literal_kind]
        return Literal(literal_datatype, literal_token.decoded_value, str(literal_token), position_of_token(literal_token))

    def variable_reference(self, meta, children):
        name_token, slot_index = children
        return VariableReference(str(name_token), slot_index, position_of_meta(meta))

    def move_call(self, meta, children):
        name_token, arguments = children
        return MoveCall(str(name_token), arguments or [], position_of_meta(meta))

    def argument_list(self, meta, children):
        return list(children)

    def catch_call(self, meta, children):
        return CatchCall(position_of_meta(meta))

    def cast_call(self, meta, children):
        cast_token, argument = children
        return CastCall(str(cast_token), argument, position_of_meta(meta))

    def same_type_call(self, meta, children):
        first_argument, second_argument = children
        return SameTypeCall(first_argument, second_argument, position_of_meta(meta))

    def count_call(self, meta, children):
        (box_name_token,) = children
        return CountCall(str(box_name_token), position_of_meta(meta))

    def withdraw_call(self, meta, children):
        box_name_token, slot_index = children
        return WithdrawCall(str(box_name_token), slot_index, position_of_meta(meta))


# ----------------------------------------------------------------------
# errors and the public entry point
# ----------------------------------------------------------------------

class PokeLexicalErrors(Exception):
    def __init__(self, lexical_errors):
        self.lexical_errors = lexical_errors
        super().__init__("\n".join(f"LEXICAL ERROR line {error.line}, column {error.column}: {error.message}"
                                   for error in lexical_errors))


class PokeSyntaxError(Exception):
    def __init__(self, message, line, column):
        self.message = message
        self.line = line
        self.column = column
        super().__init__(f"SYNTAX ERROR line {line}, column {column}: {message}")


def build_lark_parser():
    return Lark(
        GRAMMAR_PATH.read_text(encoding="utf-8"),
        parser="lalr",
        lexer=LexerPyAdapter,
        start="program",
        propagate_positions=True,
        maybe_placeholders=True,
        strict=True,  # any LALR(1) conflict is a hard error
    )


_lark_parser = None


def get_lark_parser():
    global _lark_parser
    if _lark_parser is None:
        _lark_parser = build_lark_parser()
    return _lark_parser


def describe_terminal(terminal_name):
    return TERMINAL_DISPLAY_NAMES.get(terminal_name, terminal_name)


def syntax_error_from(unexpected_token, end_of_file_token):
    offending_token = unexpected_token.token
    if offending_token.type == "$END":
        got_text = "end of file"
        line, column = end_of_file_token.line, end_of_file_token.column
    else:
        got_text = f"'{offending_token}'"
        line, column = offending_token.line, offending_token.column

    expected_names = sorted(describe_terminal(name) for name in unexpected_token.expected)
    if len(expected_names) == 1:
        message = f"expected {expected_names[0]} but got {got_text}"
    elif len(expected_names) <= MAXIMUM_EXPECTED_TOKENS_LISTED:
        message = f"expected one of {', '.join(expected_names)} but got {got_text}"
    elif "_SEMICOLON" in unexpected_token.expected:
        # The statement could have ended here. A missing ';' is by far the
        # likeliest mistake, and listing every operator that could also
        # continue the expression would bury it.
        message = f"expected ';' but got {got_text}"
    else:
        message = f"unexpected {got_text}"
    return PokeSyntaxError(message, line, column)


def parse_tree_from_source(source_text):
    """Lex and parse; return Lark's raw parse tree. Raises on the first error."""
    lexer_tokens, lexical_errors = tokenize(source_text)
    if lexical_errors:
        raise PokeLexicalErrors(lexical_errors)
    try:
        return get_lark_parser().parse(lexer_tokens)
    except UnexpectedToken as unexpected_token:
        raise syntax_error_from(unexpected_token, lexer_tokens[-1]) from None


def parse_source(source_text):
    """Lex, parse and build the AST. Returns a poke_ast.Program."""
    parse_tree = parse_tree_from_source(source_text)
    try:
        return AstBuilder().transform(parse_tree)
    except VisitError as visit_error:
        raise visit_error.orig_exc from None


# ----------------------------------------------------------------------
# LALR(1) table dump (proof that the table exists and is conflict-free)
# ----------------------------------------------------------------------

def dump_parse_table(output_path):
    """Write the ACTION/GOTO table as CSV: one row per state, one column per symbol.

    Cells read like a textbook table: s12 = shift and go to state 12,
    r: rule = reduce by that rule, g7 = goto state 7, acc = accept.
    """
    parse_table = get_lark_parser().parser.parser.parser.parse_table
    terminal_names = set()
    nonterminal_names = set()
    for state_actions in parse_table.states.values():
        for symbol_name, (action, argument) in state_actions.items():
            if action.name == "Shift" and not symbol_name.isupper() and symbol_name != "$END":
                nonterminal_names.add(symbol_name)
            else:
                terminal_names.add(symbol_name)
    terminal_columns = sorted(terminal_names)
    nonterminal_columns = sorted(nonterminal_names)

    def describe_action(action, argument, symbol_name):
        if action.name == "Shift":
            return f"g{argument}" if symbol_name in nonterminal_names else f"s{argument}"
        if argument.origin.name == "$root_program":
            return "acc"
        expansion = " ".join(symbol.name for symbol in argument.expansion) or "ε"
        return f"r: {argument.origin.name} -> {expansion}"

    with open(output_path, "w", newline="", encoding="utf-8") as output_file:
        writer = csv.writer(output_file)
        writer.writerow(["state"] + [f"ACTION {name}" for name in terminal_columns]
                        + [f"GOTO {name}" for name in nonterminal_columns])
        for state_number in sorted(parse_table.states):
            state_actions = parse_table.states[state_number]
            row = [state_number]
            for symbol_name in terminal_columns + nonterminal_columns:
                if symbol_name in state_actions:
                    action, argument = state_actions[symbol_name]
                    row.append(describe_action(action, argument, symbol_name))
                else:
                    row.append("")
            writer.writerow(row)
    return len(parse_table.states), len(terminal_columns), len(nonterminal_columns)


def start_state_number():
    return get_lark_parser().parser.parser.parser.parse_table.start_states["program"]


# ----------------------------------------------------------------------
# command line
# ----------------------------------------------------------------------

def main():
    arguments = sys.argv[1:]
    if len(arguments) == 2 and arguments[0] == "--table":
        state_count, terminal_count, nonterminal_count = dump_parse_table(arguments[1])
        print(f"LALR(1) table built with zero conflicts: {state_count} states, "
              f"{terminal_count} terminal columns, {nonterminal_count} nonterminal columns")
        print(f"start state: {start_state_number()} (Lark numbers states in its own order)")
        print(f"written to {arguments[1]}")
        return
    if not arguments or arguments[0].startswith("--") or len(arguments) > 2 \
            or (len(arguments) == 2 and arguments[1] != "--tree"):
        print("usage: python poke_parser.py <source file> [--tree]")
        print("       python poke_parser.py --table <output.csv>")
        sys.exit(2)

    source_text = Path(arguments[0]).read_text(encoding="utf-8")
    try:
        if "--tree" in arguments:
            print(parse_tree_from_source(source_text).pretty())
        print(format_ast(parse_source(source_text)))
    except (PokeLexicalErrors, PokeSyntaxError) as parse_failure:
        print(parse_failure)
        sys.exit(1)


if __name__ == "__main__":
    main()
