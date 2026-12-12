"""Semantic pass for the Pokemon-type language.

Walks the AST from parser.py before anything runs and reports everything the
rules sheet labels SEMANTIC ERROR:

    * names: undefined variables, moves and boxes, redeclarations
    * datatypes: int / float / unown / string / bool must match exactly
      (there is no implicit conversion; that is what to_int() and friends are for)
    * literals: only allowed in declarations (plus grind bounds and box indexes)
    * structure: run_away / pass_turn need a loop, recall needs a move,
      tera is once per program and never inside a loop or a move,
      battle() rules, grind counters and members are read&copy-only

Datatypes are fixed when a variable is declared, so they can be checked here.
Pokemon types are NOT checked here: a variable's Pokemon type can change every
time it is assigned to, so type battles are decided while the program runs
(interpreter.py) and reported as RUNTIME ERROR.

The pass does not stop at the first problem. Every error is collected and they
are returned in source order, the same way lexer.py reports lexical errors.
"""

from dataclasses import dataclass

from expression_text import format_expression
from lexer import TokenKind
from poke_ast import (
    BattleDefinition, Block, CatchCall, EncounterStatement, Literal, MoveCall,
    MoveDefinition, RecallStatement, UnaryOperation, VariableReference,
)

# Given to an expression that already produced an error, so that one mistake
# is reported once instead of once per expression that contains it.
UNKNOWN_DATATYPE = "unknown"

NUMERIC_DATATYPES = frozenset({"int", "float"})
ORDERABLE_DATATYPES = frozenset({"int", "float", "unown", "string"})

ARITHMETIC_OPERATORS = frozenset({"+", "-", "*", "/", "%", "**"})
EQUALITY_OPERATORS = frozenset({"==", "!="})
ORDERING_OPERATORS = frozenset({"<", "<=", ">", ">="})
LOGIC_OPERATORS = frozenset({"&&", "||"})

CAST_RESULT_DATATYPES = {"to_string": "string", "to_int": "int", "to_float": "float"}
CAST_ACCEPTED_DATATYPES = {
    "to_string": ("int", "float", "unown", "string", "bool"),
    "to_int": ("int", "float", "unown", "string", "bool"),
    "to_float": ("int", "float", "string"),
}

LITERALS_ONLY_IN_DECLARATIONS = "literals are only allowed in declarations"
CATCH_MUST_BE_ASSIGNED = "it must be assigned directly to a string variable"


@dataclass(frozen=True)
class SemanticError:
    message: str
    line: int
    column: int

    def __str__(self):
        return f"SEMANTIC ERROR line {self.line}, column {self.column}: {self.message}"


# ----------------------------------------------------------------------
# symbols and scopes
# ----------------------------------------------------------------------

@dataclass
class VariableSymbol:
    name: str
    datatype: str
    kind: str            # "variable", "parameter", "grind counter" or "grind member"
    declared_position: object

    @property
    def is_read_only(self):
        return self.kind in ("grind counter", "grind member")


@dataclass
class BoxSymbol:
    name: str
    element_datatype: str
    declared_position: object


@dataclass
class MoveSignature:
    name: str
    return_type: str     # a datatype, or "none"
    parameter_datatypes: list
    declared_position: object


class Scope:
    def __init__(self, parent_scope):
        self.parent_scope = parent_scope
        self.symbols = {}

    def lookup_here(self, name):
        return self.symbols.get(name)

    def lookup(self, name):
        scope = self
        while scope is not None:
            if name in scope.symbols:
                return scope.symbols[name]
            scope = scope.parent_scope
        return None


# ----------------------------------------------------------------------
# positions the AST does not store
# ----------------------------------------------------------------------

class TokenLocator:
    """Finds a few error columns that are on the rules sheet but not in the AST.

    The sheet points "dual type cannot repeat the same type" at the second
    type, "grind counter must be int" at the datatype and "can reach its end
    without a recall" at the move's closing brace. The AST only records where
    each node starts, so those positions are looked up in the token list from
    lexer.py. parser.py and poke_ast.py stay exactly as they are.
    """

    def __init__(self, lexer_tokens):
        self._lexer_tokens = lexer_tokens
        self._index_by_position = {
            (token.line, token.column): token_index
            for token_index, token in enumerate(lexer_tokens)
        }

    def _token_after(self, position, token_offset):
        token_index = self._index_by_position.get((position.line, position.column))
        if token_index is None or token_index + token_offset >= len(self._lexer_tokens):
            return None
        return self._lexer_tokens[token_index + token_offset]

    def _position_after(self, position, token_offset):
        """Position of the token `token_offset` tokens after the one at `position`."""
        token = self._token_after(position, token_offset)
        return token if token is not None else position

    def secondary_type_position(self, poke_type):
        # POKE_TYPE "/" POKE_TYPE
        return self._position_after(poke_type.position, 2)

    def datatype_position_after(self, poke_type):
        # POKE_TYPE [ "/" POKE_TYPE ] DATATYPE
        token_offset = 1 if poke_type.secondary_type is None else 3
        return self._position_after(poke_type.position, token_offset)

    def grind_member_datatype_position(self, grind_box_statement):
        # "grind" "(" DATATYPE
        return self._position_after(grind_box_statement.position, 2)

    def closing_brace_position(self, block):
        opening_index = self._index_by_position.get((block.position.line, block.position.column))
        if opening_index is None:
            return block.position
        brace_depth = 0
        for token in self._lexer_tokens[opening_index:]:
            if token.kind != TokenKind.SYMBOL:
                continue
            if token.lexeme == "{":
                brace_depth += 1
            elif token.lexeme == "}":
                brace_depth -= 1
                if brace_depth == 0:
                    return token
        return block.position


# ----------------------------------------------------------------------
# the analyzer
# ----------------------------------------------------------------------

class SemanticAnalyzer:
    def __init__(self, lexer_tokens):
        self.errors = []
        self._locator = TokenLocator(lexer_tokens)
        self._move_signatures = {}
        self._scope = Scope(None)
        self._loop_depth = 0
        self._current_move = None            # MoveSignature while inside a move body
        self._first_tera_position = None
        self._boxes_being_grinded = []       # BoxSymbols of the enclosing "grind (... in box)" loops

    # ---------- helpers ----------

    def _report(self, message, position):
        self.errors.append(SemanticError(message, position.line, position.column))

    def _report_undefined(self, name, position):
        if self._current_move is not None:
            self._report(f"'{name}' is not defined in move '{self._current_move.name}'", position)
        else:
            self._report(f"'{name}' is not defined", position)

    def _declare(self, symbol, position):
        existing_symbol = self._scope.lookup_here(symbol.name)
        if existing_symbol is not None:
            self._report(
                f"'{symbol.name}' is already declared on line {existing_symbol.declared_position.line}",
                position,
            )
            return
        self._scope.symbols[symbol.name] = symbol

    def _lookup_box(self, box_name, position):
        """Return the BoxSymbol called `box_name`, or report why there is none."""
        symbol = self._scope.lookup(box_name)
        if symbol is None:
            self._report_undefined(box_name, position)
            return None
        if not isinstance(symbol, BoxSymbol):
            self._report(f"'{box_name}' is not a box", position)
            return None
        return symbol

    def _resolves_to_box(self, expression):
        """True for a bare box name, like the starters in cry(starters)."""
        return (isinstance(expression, VariableReference)
                and expression.index is None
                and isinstance(self._scope.lookup(expression.name), BoxSymbol))

    def _check_box_may_change(self, box_symbol, action_description, position):
        if any(box_symbol is grinded_box for grinded_box in self._boxes_being_grinded):
            self._report(
                f"cannot {action_description} box '{box_symbol.name}' inside a grind over it; "
                f"the box cannot change within the loop",
                position,
            )

    def _check_poke_type(self, poke_type):
        if poke_type.secondary_type is not None and poke_type.secondary_type == poke_type.primary_type:
            self._report(
                f"dual type cannot repeat the same type '{poke_type.primary_type}' ({poke_type})",
                self._locator.secondary_type_position(poke_type),
            )

    # ---------- program structure ----------

    def analyze(self, program):
        move_definitions = [item for item in program.items if isinstance(item, MoveDefinition)]
        battle_definitions = [item for item in program.items if isinstance(item, BattleDefinition)]

        # Moves are collected first so a move can be called above its definition
        # and can call itself.
        for move_definition in move_definitions:
            existing_signature = self._move_signatures.get(move_definition.name)
            if existing_signature is not None:
                self._report(
                    f"move '{move_definition.name}' is already defined on line "
                    f"{existing_signature.declared_position.line}",
                    move_definition.position,
                )
                continue
            self._move_signatures[move_definition.name] = self._signature_of(move_definition)

        for extra_battle in battle_definitions[1:]:
            self._report(
                f"battle() was already defined on line {battle_definitions[0].position.line}; "
                f"a program can only have one battle",
                extra_battle.position,
            )

        program_has_battle = bool(battle_definitions)
        for item in program.items:
            if isinstance(item, MoveDefinition):
                self._check_move_definition(item)
            elif isinstance(item, BattleDefinition):
                self._check_Block(item.body)
            else:
                if program_has_battle:
                    self._report("only moves are allowed outside battle()", item.position)
                # Still checked, so a stray statement gives one error instead of
                # a second "not defined" error for everything that uses it.
                self._check_statement(item)

        self.errors.sort(key=lambda error: (error.line, error.column))
        return self.errors

    def _signature_of(self, move_definition):
        return MoveSignature(
            name=move_definition.name,
            return_type=move_definition.return_type,
            parameter_datatypes=[parameter.datatype for parameter in move_definition.parameters],
            declared_position=move_definition.position,
        )

    def _check_move_definition(self, move_definition):
        # A move only sees its own parameters and locals: it starts from an
        # empty scope, not from the scope it was written in.
        saved_state = (self._scope, self._loop_depth, self._current_move, self._boxes_being_grinded)
        self._scope = Scope(None)
        self._loop_depth = 0
        self._current_move = self._signature_of(move_definition)
        self._boxes_being_grinded = []

        for parameter in move_definition.parameters:
            self._declare(
                VariableSymbol(parameter.name, parameter.datatype, "parameter", parameter.position),
                parameter.position,
            )
        for statement in move_definition.body.statements:
            self._check_statement(statement)

        if move_definition.return_type != "none" and not self._always_recalls(move_definition.body):
            self._report(
                f"move '{move_definition.name}' must recall {move_definition.return_type}, "
                f"but can reach its end without a recall",
                self._locator.closing_brace_position(move_definition.body),
            )

        self._scope, self._loop_depth, self._current_move, self._boxes_being_grinded = saved_state

    def _always_recalls(self, statement):
        """True when every path through the statement ends in a recall.

        Loops never count: their body may run zero times.
        """
        if isinstance(statement, RecallStatement):
            return True
        if isinstance(statement, Block):
            return any(self._always_recalls(inner_statement) for inner_statement in statement.statements)
        if isinstance(statement, EncounterStatement):
            return (statement.flee_body is not None
                    and all(self._always_recalls(branch.body) for branch in statement.branches)
                    and self._always_recalls(statement.flee_body))
        return False

    # ---------- statements ----------

    def _check_statement(self, statement):
        statement_checker = getattr(self, "_check_" + type(statement).__name__)
        statement_checker(statement)

    def _check_Block(self, block):
        self._scope = Scope(self._scope)
        for statement in block.statements:
            self._check_statement(statement)
        self._scope = self._scope.parent_scope

    def _check_VariableDeclaration(self, declaration):
        self._check_poke_type(declaration.poke_type)
        # The one place a literal and catch() are both welcome.
        value_datatype = self._check_expression(declaration.initial_value, literal_role=None, catch_role=None)
        if value_datatype not in (declaration.datatype, UNKNOWN_DATATYPE):
            literal_word = " literal" if self._is_plain_literal(declaration.initial_value) else ""
            self._report(
                f"cannot assign {value_datatype}{literal_word} to {declaration.datatype} "
                f"variable '{declaration.name}'",
                declaration.initial_value.position,
            )
        # Declared after its value is checked, so "fire int x = x;" is an error.
        self._declare(
            VariableSymbol(declaration.name, declaration.datatype, "variable", declaration.position),
            declaration.position,
        )

    def _check_BoxDeclaration(self, declaration):
        for element in declaration.elements:
            self._check_box_element(element, declaration.element_datatype, declaration.name)
        self._declare(
            BoxSymbol(declaration.name, declaration.element_datatype, declaration.position),
            declaration.position,
        )

    def _check_box_element(self, element, element_datatype, box_name):
        actual_datatype = self._check_expression(element, literal_role="a box element", catch_role="a box element")
        if actual_datatype not in (element_datatype, UNKNOWN_DATATYPE):
            self._report(
                f"cannot store {actual_datatype} '{format_expression(element)}' "
                f"in {element_datatype} box '{box_name}'",
                element.position,
            )

    def _check_AssignmentStatement(self, assignment):
        target = assignment.target
        target_symbol = self._scope.lookup(target.name)
        target_datatype = UNKNOWN_DATATYPE
        target_description = f"variable '{target.name}'"

        if target_symbol is None:
            self._report_undefined(target.name, target.position)
            if target.index is not None:
                self._check_box_index(target.index)
        elif isinstance(target_symbol, BoxSymbol):
            if target.index is None:
                self._report(
                    f"cannot assign to box '{target.name}' as a whole; assign to a slot like {target.name}[0]",
                    target.position,
                )
            else:
                self._check_box_index(target.index)
                self._check_box_may_change(target_symbol, "write into a slot of", assignment.position)
                target_datatype = target_symbol.element_datatype
                target_description = f"a slot of {target_datatype} box '{target.name}'"
        elif target.index is not None:
            self._report(f"'{target.name}' is not a box", target.position)
            self._check_box_index(target.index)
        else:
            if target_symbol.is_read_only:
                self._report(
                    f"cannot assign to '{target.name}'; {target_symbol.kind} is read&copy-only",
                    assignment.position,
                )
            target_datatype = target_symbol.datatype
            target_description = f"{target_datatype} variable '{target.name}'"

        if assignment.operator == "=":
            # catch() has no Pokemon type of its own, so it may be assigned directly.
            value_datatype = self._check_expression(
                assignment.value, literal_role="an assigned value", catch_role=None)
        else:
            # "a += b" is "a = a + b": b is an operand of that "+".
            operand_datatype = self._check_expression(
                assignment.value, literal_role="an operand", catch_role="an operand")
            value_datatype = self._arithmetic_datatype(
                assignment.operator[:-1], target_datatype, operand_datatype, assignment.value.position)

        if UNKNOWN_DATATYPE not in (target_datatype, value_datatype) and value_datatype != target_datatype:
            self._report(f"cannot assign {value_datatype} to {target_description}", assignment.value.position)

    def _check_CallStatement(self, call_statement):
        if isinstance(call_statement.call, MoveCall):
            self._check_move_call(call_statement.call, used_as_value=False)
        else:
            self._check_WithdrawCall(call_statement.call)

    def _check_CryStatement(self, cry_statement):
        if self._resolves_to_box(cry_statement.value):
            return  # cry(starters) prints the whole box
        self._check_expression(cry_statement.value, literal_role="an argument", catch_role="an argument")

    def _check_TeraStatement(self, tera_statement):
        if self._loop_depth > 0 or self._current_move is not None:
            self._report("tera cannot be used inside a loop or a move", tera_statement.position)
        elif self._first_tera_position is not None:
            self._report(
                f"tera was already used on line {self._first_tera_position.line}; "
                f"it can only be used once per program",
                tera_statement.position,
            )
        else:
            self._first_tera_position = tera_statement.position

        target_symbol = self._scope.lookup(tera_statement.variable_name)
        if target_symbol is None:
            self._report_undefined(tera_statement.variable_name, tera_statement.position)
        elif isinstance(target_symbol, BoxSymbol):
            self._report(
                f"tera only works on a variable, but '{tera_statement.variable_name}' is a box",
                tera_statement.position,
            )

    def _check_DepositStatement(self, deposit_statement):
        box_symbol = self._lookup_box(deposit_statement.box_name, deposit_statement.position)
        if box_symbol is None:
            self._check_expression(deposit_statement.value, literal_role="a box element", catch_role="a box element")
            return
        self._check_box_may_change(box_symbol, "deposit into", deposit_statement.position)
        self._check_box_element(deposit_statement.value, box_symbol.element_datatype, box_symbol.name)

    def _check_EncounterStatement(self, encounter_statement):
        for branch_index, branch in enumerate(encounter_statement.branches):
            keyword = "encounter" if branch_index == 0 else "reencounter"
            self._check_condition(branch.condition, keyword)
            self._check_statement(branch.body)
        if encounter_statement.flee_body is not None:
            self._check_statement(encounter_statement.flee_body)

    def _check_WhileStandingStatement(self, while_statement):
        self._check_condition(while_statement.condition, "while_standing")
        self._loop_depth += 1
        self._check_statement(while_statement.body)
        self._loop_depth -= 1

    def _check_condition(self, condition, keyword):
        condition_datatype = self._check_expression(condition, literal_role="a condition", catch_role="a condition")
        if condition_datatype not in ("bool", UNKNOWN_DATATYPE):
            self._report(f"{keyword} condition must be bool, got {condition_datatype}", condition.position)

    def _check_GrindRangeStatement(self, grind_statement):
        self._check_poke_type(grind_statement.counter_poke_type)
        if grind_statement.counter_datatype != "int":
            self._report(
                f"grind counter must be int, got {grind_statement.counter_datatype}",
                self._locator.datatype_position_after(grind_statement.counter_poke_type),
            )
        for bound in (grind_statement.start_value, grind_statement.end_value):
            # A bound may be an int literal: its Pokemon type would be ignored anyway.
            bound_datatype = self._check_expression(bound, literal_role=None, catch_role="a grind bound")
            if bound_datatype not in ("int", UNKNOWN_DATATYPE):
                self._report(f"grind bound must be int, got {bound_datatype}", bound.position)

        self._scope = Scope(self._scope)
        self._declare(
            VariableSymbol(grind_statement.counter_name, "int", "grind counter", grind_statement.position),
            grind_statement.position,
        )
        self._loop_depth += 1
        self._check_statement(grind_statement.body)
        self._loop_depth -= 1
        self._scope = self._scope.parent_scope

    def _check_GrindBoxStatement(self, grind_statement):
        box_symbol = self._lookup_box(grind_statement.box_name, grind_statement.position)
        if box_symbol is not None and grind_statement.member_datatype != box_symbol.element_datatype:
            self._report(
                f"grind member must be {box_symbol.element_datatype} to match box "
                f"'{box_symbol.name}', got {grind_statement.member_datatype}",
                self._locator.grind_member_datatype_position(grind_statement),
            )

        self._scope = Scope(self._scope)
        self._declare(
            VariableSymbol(grind_statement.member_name, grind_statement.member_datatype,
                           "grind member", grind_statement.position),
            grind_statement.position,
        )
        if box_symbol is not None:
            self._boxes_being_grinded.append(box_symbol)
        self._loop_depth += 1
        self._check_statement(grind_statement.body)
        self._loop_depth -= 1
        if box_symbol is not None:
            self._boxes_being_grinded.pop()
        self._scope = self._scope.parent_scope

    def _check_RunAwayStatement(self, run_away_statement):
        if self._loop_depth == 0:
            self._report("run_away can only be used inside a loop", run_away_statement.position)

    def _check_PassTurnStatement(self, pass_turn_statement):
        if self._loop_depth == 0:
            self._report("pass_turn can only be used inside a loop", pass_turn_statement.position)

    def _check_RecallStatement(self, recall_statement):
        recalled_value = recall_statement.value
        if self._current_move is None:
            self._report("recall can only be used inside a move", recall_statement.position)
            if recalled_value is not None:
                self._check_expression(recalled_value, literal_role="a recall value", catch_role="a recall value")
            return

        move_name = self._current_move.name
        return_type = self._current_move.return_type
        if return_type == "none":
            if recalled_value is not None:
                self._report(f"move '{move_name}' returns none and cannot recall a value", recalled_value.position)
            return
        if recalled_value is None:
            self._report(
                f"move '{move_name}' must recall {return_type}, but this recall has no value",
                recall_statement.position,
            )
            return
        recalled_datatype = self._check_expression(
            recalled_value, literal_role="a recall value", catch_role="a recall value")
        if recalled_datatype not in (return_type, UNKNOWN_DATATYPE):
            self._report(
                f"move '{move_name}' must recall {return_type}, got {recalled_datatype}",
                recalled_value.position,
            )

    # ---------- expressions ----------

    @staticmethod
    def _is_plain_literal(expression):
        """A literal, or a number literal with a minus sign in front (-3)."""
        if isinstance(expression, Literal):
            return True
        return (isinstance(expression, UnaryOperation)
                and expression.operator == "-"
                and isinstance(expression.operand, Literal)
                and expression.operand.literal_datatype in NUMERIC_DATATYPES)

    def _check_expression(self, expression, literal_role, catch_role):
        """Check an expression and return its datatype.

        literal_role says what a bare literal would be in this spot ("an operand",
        "an argument", ...) for the error message; None means a literal is allowed
        here. catch_role does the same for a bare catch().
        """
        if self._is_plain_literal(expression) and literal_role is None:
            if isinstance(expression, Literal):
                return expression.literal_datatype
            return expression.operand.literal_datatype
        if isinstance(expression, Literal):
            self._report(
                f"cannot use literal '{expression.lexeme}' as {literal_role}; {LITERALS_ONLY_IN_DECLARATIONS}",
                expression.position,
            )
            return UNKNOWN_DATATYPE
        if isinstance(expression, CatchCall):
            if catch_role is not None:
                self._report(
                    f"catch() cannot be used as {catch_role}; {CATCH_MUST_BE_ASSIGNED}",
                    expression.position,
                )
            return "string"
        expression_checker = getattr(self, "_check_" + type(expression).__name__)
        return expression_checker(expression)

    def _check_operand(self, operand):
        return self._check_expression(operand, literal_role="an operand", catch_role="an operand")

    def _check_argument(self, argument):
        return self._check_expression(argument, literal_role="an argument", catch_role="an argument")

    def _check_box_index(self, index_expression):
        # "Index can be int literal or an int variable, any Pokemon type will do."
        index_datatype = self._check_expression(index_expression, literal_role=None, catch_role="a box index")
        if index_datatype not in ("int", UNKNOWN_DATATYPE):
            self._report(f"box index must be int, got {index_datatype}", index_expression.position)

    def _check_VariableReference(self, reference):
        symbol = self._scope.lookup(reference.name)
        if symbol is None:
            self._report_undefined(reference.name, reference.position)
            if reference.index is not None:
                self._check_box_index(reference.index)
            return UNKNOWN_DATATYPE
        if isinstance(symbol, BoxSymbol):
            if reference.index is None:
                self._report(
                    f"box '{reference.name}' cannot be used as a value; a box has no Pokemon type "
                    f"(use a slot like {reference.name}[0])",
                    reference.position,
                )
                return UNKNOWN_DATATYPE
            self._check_box_index(reference.index)
            return symbol.element_datatype
        if reference.index is not None:
            self._report(f"'{reference.name}' is not a box", reference.position)
            self._check_box_index(reference.index)
            return UNKNOWN_DATATYPE
        return symbol.datatype

    def _check_MoveCall(self, move_call):
        return self._check_move_call(move_call, used_as_value=True)

    def _check_move_call(self, move_call, used_as_value):
        signature = self._move_signatures.get(move_call.move_name)
        if signature is None:
            self._report(f"move '{move_call.move_name}' is not defined", move_call.position)
        elif len(move_call.arguments) != len(signature.parameter_datatypes):
            expected_count = len(signature.parameter_datatypes)
            argument_word = "argument" if expected_count == 1 else "arguments"
            self._report(
                f"move '{move_call.move_name}' takes {expected_count} {argument_word}, "
                f"got {len(move_call.arguments)}",
                move_call.position,
            )

        for argument_index, argument in enumerate(move_call.arguments):
            if self._resolves_to_box(argument):
                self._report(
                    f"box '{argument.name}' cannot be passed into a move; a box has no Pokemon type",
                    argument.position,
                )
                continue
            argument_datatype = self._check_argument(argument)
            if signature is None or argument_index >= len(signature.parameter_datatypes):
                continue
            parameter_datatype = signature.parameter_datatypes[argument_index]
            if argument_datatype not in (parameter_datatype, UNKNOWN_DATATYPE):
                self._report(
                    f"argument {argument_index + 1} of '{move_call.move_name}' must be "
                    f"{parameter_datatype}, got {argument_datatype}",
                    argument.position,
                )

        if signature is None:
            return UNKNOWN_DATATYPE
        if signature.return_type == "none":
            if used_as_value:
                self._report(
                    f"move '{move_call.move_name}' returns none and cannot be used as a value",
                    move_call.position,
                )
            return UNKNOWN_DATATYPE
        return signature.return_type

    def _check_CastCall(self, cast_call):
        argument_datatype = self._check_argument(cast_call.argument)
        accepted_datatypes = CAST_ACCEPTED_DATATYPES[cast_call.cast_name]
        if argument_datatype not in accepted_datatypes and argument_datatype != UNKNOWN_DATATYPE:
            accepted_text = ", ".join(accepted_datatypes[:-1]) + " or " + accepted_datatypes[-1]
            self._report(
                f"{cast_call.cast_name}() cannot convert {argument_datatype}; it accepts {accepted_text}",
                cast_call.argument.position,
            )
        return CAST_RESULT_DATATYPES[cast_call.cast_name]

    def _check_SameTypeCall(self, same_type_call):
        # Different datatypes do not matter, only the Pokemon types are compared.
        self._check_argument(same_type_call.first_argument)
        self._check_argument(same_type_call.second_argument)
        return "bool"

    def _check_CountCall(self, count_call):
        self._lookup_box(count_call.box_name, count_call.position)
        return "int"

    def _check_WithdrawCall(self, withdraw_call):
        box_symbol = self._lookup_box(withdraw_call.box_name, withdraw_call.position)
        self._check_box_index(withdraw_call.slot_index)
        if box_symbol is None:
            return UNKNOWN_DATATYPE
        self._check_box_may_change(box_symbol, "withdraw from", withdraw_call.position)
        return box_symbol.element_datatype

    def _check_UnaryOperation(self, unary_operation):
        operand_datatype = self._check_operand(unary_operation.operand)
        if operand_datatype == UNKNOWN_DATATYPE:
            return UNKNOWN_DATATYPE
        if unary_operation.operator == "!":
            if operand_datatype != "bool":
                self._report(f"operand of '!' must be bool, got {operand_datatype}", unary_operation.operand.position)
            return "bool"
        if operand_datatype not in NUMERIC_DATATYPES:
            self._report(
                f"operand of '-' must be int or float, got {operand_datatype}",
                unary_operation.operand.position,
            )
            return UNKNOWN_DATATYPE
        return operand_datatype

    def _check_BinaryOperation(self, binary_operation):
        operator = binary_operation.operator
        left_datatype = self._check_operand(binary_operation.left_operand)
        right_datatype = self._check_operand(binary_operation.right_operand)

        if operator in LOGIC_OPERATORS:
            # There is no truthiness: both sides must already be bool.
            for operand, operand_datatype in ((binary_operation.left_operand, left_datatype),
                                              (binary_operation.right_operand, right_datatype)):
                if operand_datatype not in ("bool", UNKNOWN_DATATYPE):
                    self._report(f"operand of '{operator}' must be bool, got {operand_datatype}", operand.position)
            return "bool"

        if binary_operation.is_type_comparison:
            return "bool"  # only the Pokemon types fight, the values are skipped

        if operator in EQUALITY_OPERATORS or operator in ORDERING_OPERATORS:
            if UNKNOWN_DATATYPE in (left_datatype, right_datatype):
                return "bool"
            if left_datatype != right_datatype:
                self._report(
                    f"cannot compare {left_datatype} with {right_datatype} using '{operator}'; "
                    f"both sides must have the same datatype",
                    binary_operation.operator_position,
                )
            elif operator in ORDERING_OPERATORS and left_datatype not in ORDERABLE_DATATYPES:
                self._report(
                    f"operator '{operator}' cannot be used on {left_datatype}",
                    binary_operation.operator_position,
                )
            return "bool"

        return self._arithmetic_datatype(operator, left_datatype, right_datatype, binary_operation.operator_position)

    def _arithmetic_datatype(self, operator, left_datatype, right_datatype, error_position):
        """Datatype of "left operator right" for + - * / % **."""
        if UNKNOWN_DATATYPE in (left_datatype, right_datatype):
            return UNKNOWN_DATATYPE
        if left_datatype != right_datatype:
            conversion_hint = ""
            if {left_datatype, right_datatype} == NUMERIC_DATATYPES:
                conversion_hint = " (convert one side with to_int() or to_float())"
            self._report(
                f"operands of '{operator}' must have the same datatype, got {left_datatype} "
                f"and {right_datatype}{conversion_hint}",
                error_position,
            )
            return UNKNOWN_DATATYPE
        if left_datatype in NUMERIC_DATATYPES:
            return left_datatype
        if left_datatype == "string" and operator == "+":
            return "string"  # string concatenation
        self._report(f"operator '{operator}' cannot be used on {left_datatype}", error_position)
        return UNKNOWN_DATATYPE


def analyze(program, lexer_tokens):
    """Run the semantic pass. Returns a list of SemanticError (empty when the program is fine)."""
    return SemanticAnalyzer(lexer_tokens).analyze(program)
