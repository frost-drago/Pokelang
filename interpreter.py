"""Tree-walking interpreter for the Pokemon-type language.

Pipeline:
    source text --lexer.py--> tokens --parser.py--> AST --semantic.py--> checked AST
                --interpreter.py--> output

By the time a program gets here its names and datatypes are already known to be
correct (semantic.py). What is left for run time is everything that depends on
values: the type battles, box slots, casts of text the user typed, division.

Every value carries a Pokemon type next to its datatype. The three kinds of
type battle on the rules sheet all use the same multiplier from type_chart.py:

    assignment        the new value attacks the variable.
                      > 1  the variable takes the value AND the attacker's type
                      = 1  the variable takes the value, keeps its own type
                      < 1  RUNTIME ERROR, nothing changes
    normal operators  the right operand attacks the left operand.
                      > 1  the result takes the right operand's type
                      else the result takes the left operand's type
    @ operators       the right operand attacks the left operand; the multiplier
                      decides Hit or Miss and whose type the bool takes
                      (TYPE_OPERATOR_RULES below is the table from the sheet)

With --verbose every type battle is narrated before its result is used, the
way a Pokemon game would:

    bulbasaur [grass/poison] hits to_change [water], it's super effective! to_change's type has changed to [grass/poison].
    charmander [fire] hits snorlax [normal].

Usage:
    python interpreter.py program.poke
    python interpreter.py program.poke --verbose
"""

import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from expression_text import format_expression
from lexer import tokenize
from poke_ast import (
    BattleDefinition, BinaryOperation, MoveCall, MoveDefinition, UnaryOperation,
    VariableReference,
)
from semantic import analyze
from type_chart import describe_failed_attack, effectiveness, format_poke_types

# The parser file is called parser.py, but its own usage text and pokelang.lark
# call it poke_parser.py. Either name works.
try:
    from poke_parser import PokeLexicalErrors, PokeSyntaxError, parse_source
except ImportError:
    from parser import PokeLexicalErrors, PokeSyntaxError, parse_source

# A move that never reaches a recall would otherwise crash Python itself.
MAXIMUM_MOVE_CALL_DEPTH = 500
PYTHON_RECURSION_LIMIT = 20000

DIGITS_ONLY_PATTERN = re.compile(r"[0-9]+")
DIGITS_WITH_ONE_POINT_PATTERN = re.compile(r"[0-9]+\.?[0-9]*|\.[0-9]+")

# Type comparison operators: "defender @op attacker".
# operator -> (is it a Hit for this multiplier?, whose type on a Hit, whose type on a Miss)
DEFENDER = "defender"   # var_1, the left operand
ATTACKER = "attacker"   # var_2, the right operand
TYPE_OPERATOR_RULES = {
    "@<":  (lambda multiplier: multiplier > 1,  ATTACKER, DEFENDER),
    "@<=": (lambda multiplier: multiplier >= 1, ATTACKER, DEFENDER),
    "@>":  (lambda multiplier: multiplier < 1,  DEFENDER, ATTACKER),
    "@>=": (lambda multiplier: multiplier <= 1, DEFENDER, ATTACKER),
    "@==": (lambda multiplier: multiplier == 1, DEFENDER, ATTACKER),
    "@!=": (lambda multiplier: multiplier != 1, DEFENDER, ATTACKER),
}

COMPARISON_FUNCTIONS = {
    "==": lambda left, right: left == right,
    "!=": lambda left, right: left != right,
    "<": lambda left, right: left < right,
    "<=": lambda left, right: left <= right,
    ">": lambda left, right: left > right,
    ">=": lambda left, right: left >= right,
}


class PokeRuntimeError(Exception):
    def __init__(self, message, position):
        self.message = message
        self.line = position.line
        self.column = position.column
        super().__init__(f"RUNTIME ERROR line {self.line}, column {self.column}: {message}")


# ----------------------------------------------------------------------
# run-time values
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class Value:
    """One value: what it is, and which Pokemon type it currently has.

    poke_types is a tuple like ("grass", "poison"). It is None only for the
    two things that have no Pokemon type: a literal and the text from catch().
    """
    datatype: str          # "int", "float", "unown", "string" or "bool"
    raw_value: object      # the Python value: 4, 4.0, "s", "Pika!", True
    poke_types: object


@dataclass
class Variable:
    """A named slot in memory. Its datatype never changes, its Pokemon type can."""
    datatype: str
    raw_value: object
    poke_types: tuple

    def read(self):
        return Value(self.datatype, self.raw_value, self.poke_types)


@dataclass
class Box:
    """A growable list. The box itself has no Pokemon type, only its elements do."""
    name: str
    element_datatype: str
    elements: list         # list of Variable, one per slot


class Environment:
    """One scope of names. A lookup that misses here continues in the parent."""

    def __init__(self, parent_environment=None):
        self.parent_environment = parent_environment
        self.names = {}

    def define(self, name, variable_or_box):
        self.names[name] = variable_or_box

    def lookup(self, name):
        environment = self
        while environment is not None:
            if name in environment.names:
                return environment.names[name]
            environment = environment.parent_environment
        raise KeyError(name)  # cannot happen after the semantic pass


# Loops and moves are left early by raising one of these and catching it at
# the loop or the move call.
class RunAwaySignal(Exception):
    pass


class PassTurnSignal(Exception):
    pass


class RecallSignal(Exception):
    def __init__(self, recalled_value):
        self.recalled_value = recalled_value


def format_raw_value(value):
    """How cry() and to_string() show a value."""
    if value.datatype == "bool":
        return "Hit" if value.raw_value else "Miss"
    if value.datatype == "float":
        return repr(value.raw_value)   # 4.0 stays "4.0"
    return str(value.raw_value)


def format_cry_line(value):
    return f"{format_poke_types(value.poke_types)}: {format_raw_value(value)}"


# ----------------------------------------------------------------------
# the interpreter
# ----------------------------------------------------------------------

class Interpreter:
    def __init__(self, read_input_line=input, write_output_line=print, verbose=False):
        self._read_input_line = read_input_line
        self._write_output_line = write_output_line
        self._verbose = verbose
        self._move_definitions = {}
        self._environment = Environment()
        self._move_call_depth = 0

    # ---------- program ----------

    def run(self, program):
        for item in program.items:
            if isinstance(item, MoveDefinition):
                self._move_definitions[item.name] = item

        battle_definitions = [item for item in program.items if isinstance(item, BattleDefinition)]
        if battle_definitions:
            self._execute_Block(battle_definitions[0].body)
            return
        # No battle(): the file is one big battle, run from top to bottom.
        for item in program.items:
            if not isinstance(item, MoveDefinition):
                self._execute(item)

    # ---------- type battles ----------

    def _narrate_battle(self, attacker_text, attacker_types, defender_text, defender_types,
                        multiplier, aftermath=""):
        """--verbose: print one line of battle text. Does nothing without the flag.

        Neutral damage gets no flavor text, like in the games.
        """
        if not self._verbose:
            return
        battle_line = (f"{attacker_text} [{format_poke_types(attacker_types)}] hits "
                       f"{defender_text} [{format_poke_types(defender_types)}]")
        if multiplier > 1:
            battle_line += ", it's super effective!"
        elif multiplier == 1:
            battle_line += "."
        elif multiplier == 0:
            battle_line += ", it has no effect..."
        else:
            battle_line += ", it's not very effective..."
        if aftermath:
            battle_line += " " + aftermath
        self._write_output_line(battle_line)

    @staticmethod
    def _combatant_text(expression):
        """Name of an attacker or defender for the battle text.

        A variable fights under its own name. A temporary result has no name,
        so it fights as the expression that made it, in ( ) to keep it readable.
        """
        expression_text = format_expression(expression)
        if isinstance(expression, (BinaryOperation, UnaryOperation)):
            return f"({expression_text})"
        return expression_text

    def _assign(self, variable, incoming_value, value_expression, target_text):
        """Store incoming_value in variable, if it wins or draws the type battle."""
        if incoming_value.poke_types is None:
            # A literal or catch(): nothing attacks, the variable keeps its type.
            variable.raw_value = incoming_value.raw_value
            return
        multiplier = effectiveness(incoming_value.poke_types, variable.poke_types)
        if multiplier < 1:
            self._narrate_battle(
                self._combatant_text(value_expression), incoming_value.poke_types,
                target_text, variable.poke_types, multiplier,
                aftermath=f"{target_text} is not changed.",
            )
            raise PokeRuntimeError(
                f"cannot assign '{format_expression(value_expression)}' "
                f"({format_poke_types(incoming_value.poke_types)}) to '{target_text}' "
                f"({format_poke_types(variable.poke_types)}): {describe_failed_attack(multiplier)}",
                value_expression.position,
            )
        aftermath = ""
        if multiplier > 1 and incoming_value.poke_types != variable.poke_types:
            aftermath = (f"{target_text}'s type has changed to "
                         f"[{format_poke_types(incoming_value.poke_types)}].")
        self._narrate_battle(
            self._combatant_text(value_expression), incoming_value.poke_types,
            target_text, variable.poke_types, multiplier, aftermath,
        )
        variable.raw_value = incoming_value.raw_value
        if multiplier > 1:
            variable.poke_types = incoming_value.poke_types

    # ---------- statements ----------

    def _execute(self, statement):
        statement_executor = getattr(self, "_execute_" + type(statement).__name__)
        statement_executor(statement)

    def _execute_Block(self, block):
        enclosing_environment = self._environment
        self._environment = Environment(enclosing_environment)
        try:
            for statement in block.statements:
                self._execute(statement)
        finally:
            self._environment = enclosing_environment

    def _execute_VariableDeclaration(self, declaration):
        declared_types = (declaration.poke_type.primary_type,)
        if declaration.poke_type.secondary_type is not None:
            declared_types += (declaration.poke_type.secondary_type,)
        # A declaration is the variable's first battle: it starts out with the
        # declared type and the initial value attacks it.
        variable = Variable(declaration.datatype, None, declared_types)
        initial_value = self._evaluate(declaration.initial_value)
        self._assign(variable, initial_value, declaration.initial_value, declaration.name)
        self._environment.define(declaration.name, variable)

    def _execute_BoxDeclaration(self, declaration):
        elements = []
        for element_expression in declaration.elements:
            element_value = self._evaluate(element_expression)
            elements.append(Variable(element_value.datatype, element_value.raw_value, element_value.poke_types))
        self._environment.define(declaration.name, Box(declaration.name, declaration.element_datatype, elements))

    def _execute_AssignmentStatement(self, assignment):
        target = assignment.target
        if target.index is None:
            target_variable = self._environment.lookup(target.name)
        else:
            target_variable = self._box_slot(self._environment.lookup(target.name), target.index)

        if assignment.operator == "=":
            incoming_value = self._evaluate(assignment.value)
            value_expression = assignment.value
        else:
            # "a += b" is "a = a + b". The error text on the sheet shows the long
            # form, pointed at b, so the same node is built here.
            value_expression = BinaryOperation(
                operator=assignment.operator[:-1],
                left_operand=VariableReference(target.name, target.index, target.position),
                right_operand=assignment.value,
                position=assignment.value.position,
                operator_position=assignment.value.position,
            )
            incoming_value = self._apply_binary_operator(
                value_expression, target_variable.read(), self._evaluate(assignment.value))

        self._assign(target_variable, incoming_value, value_expression, format_expression(target))

    def _execute_CallStatement(self, call_statement):
        if isinstance(call_statement.call, MoveCall):
            self._call_move(call_statement.call)   # a recalled value is thrown away
        else:
            self._evaluate(call_statement.call)    # withdraw(...) used only to remove a slot

    def _execute_CryStatement(self, cry_statement):
        value_expression = cry_statement.value
        if isinstance(value_expression, VariableReference) and value_expression.index is None:
            variable_or_box = self._environment.lookup(value_expression.name)
            if isinstance(variable_or_box, Box):
                element_texts = ", ".join(format_cry_line(element.read()) for element in variable_or_box.elements)
                self._write_output_line(f"[{element_texts}]")
                return
        self._write_output_line(format_cry_line(self._evaluate(value_expression)))

    def _execute_TeraStatement(self, tera_statement):
        # Not an attack: any single type works and the value does not change.
        self._environment.lookup(tera_statement.variable_name).poke_types = (tera_statement.target_poke_type,)

    def _execute_DepositStatement(self, deposit_statement):
        box = self._environment.lookup(deposit_statement.box_name)
        deposited_value = self._evaluate(deposit_statement.value)
        box.elements.append(Variable(deposited_value.datatype, deposited_value.raw_value, deposited_value.poke_types))

    def _execute_EncounterStatement(self, encounter_statement):
        for branch in encounter_statement.branches:
            # Only Hit or Miss is read; the bool's Pokemon type is ignored.
            if self._evaluate(branch.condition).raw_value:
                self._execute(branch.body)
                return
        if encounter_statement.flee_body is not None:
            self._execute(encounter_statement.flee_body)

    def _execute_WhileStandingStatement(self, while_statement):
        while self._evaluate(while_statement.condition).raw_value:
            try:
                self._execute(while_statement.body)
            except PassTurnSignal:
                continue
            except RunAwaySignal:
                break

    def _execute_GrindRangeStatement(self, grind_statement):
        # The Pokemon types of the two bounds are ignored, only the numbers count.
        start_number = self._evaluate(grind_statement.start_value).raw_value
        end_number = self._evaluate(grind_statement.end_value).raw_value
        counter_types = (grind_statement.counter_poke_type.primary_type,)
        if grind_statement.counter_poke_type.secondary_type is not None:
            counter_types += (grind_statement.counter_poke_type.secondary_type,)

        # Both bounds are inclusive; start > end runs zero times.
        for counter_number in range(start_number, end_number + 1):
            counter_variable = Variable("int", counter_number, counter_types)
            if not self._run_loop_body(grind_statement.body, grind_statement.counter_name, counter_variable):
                break

    def _execute_GrindBoxStatement(self, grind_statement):
        box = self._environment.lookup(grind_statement.box_name)
        # The semantic pass guarantees the box cannot change inside the loop.
        for element in list(box.elements):
            # Each member is a copy and keeps its own Pokemon type.
            member_variable = Variable(element.datatype, element.raw_value, element.poke_types)
            if not self._run_loop_body(grind_statement.body, grind_statement.member_name, member_variable):
                break

    def _run_loop_body(self, body, loop_variable_name, loop_variable):
        """Run one grind iteration. Returns False when the loop was left with run_away."""
        enclosing_environment = self._environment
        self._environment = Environment(enclosing_environment)
        self._environment.define(loop_variable_name, loop_variable)
        try:
            self._execute(body)
        except PassTurnSignal:
            pass
        except RunAwaySignal:
            return False
        finally:
            self._environment = enclosing_environment
        return True

    def _execute_RunAwayStatement(self, run_away_statement):
        raise RunAwaySignal()

    def _execute_PassTurnStatement(self, pass_turn_statement):
        raise PassTurnSignal()

    def _execute_RecallStatement(self, recall_statement):
        if recall_statement.value is None:
            raise RecallSignal(None)
        raise RecallSignal(self._evaluate(recall_statement.value))

    # ---------- expressions ----------

    def _evaluate(self, expression):
        expression_evaluator = getattr(self, "_evaluate_" + type(expression).__name__)
        return expression_evaluator(expression)

    def _evaluate_Literal(self, literal):
        return Value(literal.literal_datatype, literal.value, None)

    def _evaluate_VariableReference(self, reference):
        variable_or_box = self._environment.lookup(reference.name)
        if reference.index is None:
            return variable_or_box.read()
        return self._box_slot(variable_or_box, reference.index).read()

    def _box_slot_number(self, box, index_expression):
        slot_number = self._evaluate(index_expression).raw_value
        if not 0 <= slot_number < len(box.elements):
            raise PokeRuntimeError(
                f"slot {slot_number} is out of range for box '{box.name}' (count is {len(box.elements)})",
                index_expression.position,
            )
        return slot_number

    def _box_slot(self, box, index_expression):
        return box.elements[self._box_slot_number(box, index_expression)]

    def _evaluate_MoveCall(self, move_call):
        return self._call_move(move_call)

    def _call_move(self, move_call):
        move_definition = self._move_definitions[move_call.move_name]

        # Parameters have no Pokemon type of their own: each one is a copy of
        # its argument, Pokemon type included. No battle happens here.
        move_environment = Environment()
        for parameter, argument_expression in zip(move_definition.parameters, move_call.arguments):
            argument_value = self._evaluate(argument_expression)
            move_environment.define(
                parameter.name,
                Variable(argument_value.datatype, argument_value.raw_value, argument_value.poke_types),
            )

        if self._move_call_depth >= MAXIMUM_MOVE_CALL_DEPTH:
            raise PokeRuntimeError(
                f"move '{move_call.move_name}' is nested more than {MAXIMUM_MOVE_CALL_DEPTH} calls deep; "
                f"it probably never reaches a recall",
                move_call.position,
            )

        # A move only sees its own parameters and locals.
        callers_environment = self._environment
        self._environment = move_environment
        self._move_call_depth += 1
        try:
            for statement in move_definition.body.statements:
                self._execute(statement)
        except RecallSignal as recall_signal:
            return recall_signal.recalled_value
        finally:
            self._move_call_depth -= 1
            self._environment = callers_environment
        return None

    def _evaluate_CatchCall(self, catch_call):
        try:
            typed_text = self._read_input_line()
        except EOFError:
            raise PokeRuntimeError("catch() found no more input to read", catch_call.position) from None
        return Value("string", typed_text, None)

    def _evaluate_CastCall(self, cast_call):
        argument_value = self._evaluate(cast_call.argument)
        argument_position = cast_call.argument.position
        if cast_call.cast_name == "to_string":
            converted_value = format_raw_value(argument_value)
        elif cast_call.cast_name == "to_int":
            converted_value = self._convert_to_int(argument_value, argument_position)
        else:
            converted_value = self._convert_to_float(argument_value, argument_position)
        # A cast never changes the Pokemon type.
        datatype = {"to_string": "string", "to_int": "int", "to_float": "float"}[cast_call.cast_name]
        return Value(datatype, converted_value, argument_value.poke_types)

    def _convert_to_int(self, argument_value, argument_position):
        raw_value = argument_value.raw_value
        if argument_value.datatype == "float":
            return math.floor(raw_value)
        if argument_value.datatype == "unown":
            return ord(raw_value)
        if argument_value.datatype == "bool":
            return 1 if raw_value else 0
        if argument_value.datatype == "string":
            if DIGITS_ONLY_PATTERN.fullmatch(raw_value) is None:
                raise PokeRuntimeError(
                    f"to_int() cannot convert string '{raw_value}' to int; text must be digits only",
                    argument_position,
                )
            return int(raw_value)
        return raw_value

    def _convert_to_float(self, argument_value, argument_position):
        raw_value = argument_value.raw_value
        if argument_value.datatype == "string":
            if DIGITS_WITH_ONE_POINT_PATTERN.fullmatch(raw_value) is None:
                raise PokeRuntimeError(
                    f"to_float() cannot convert string '{raw_value}' to float; "
                    f"text must be digits with at most one decimal point",
                    argument_position,
                )
        try:
            return float(raw_value)
        except OverflowError:
            raise PokeRuntimeError("to_float() cannot convert a number this large", argument_position) from None

    def _evaluate_SameTypeCall(self, same_type_call):
        first_value = self._evaluate(same_type_call.first_argument)
        second_value = self._evaluate(same_type_call.second_argument)
        # flying/fire and fire/flying are the same; grass and grass/poison are not.
        is_same_type = set(first_value.poke_types) == set(second_value.poke_types)
        return Value("bool", is_same_type, first_value.poke_types)

    def _evaluate_CountCall(self, count_call):
        box = self._environment.lookup(count_call.box_name)
        return Value("int", len(box.elements), ("normal",))

    def _evaluate_WithdrawCall(self, withdraw_call):
        box = self._environment.lookup(withdraw_call.box_name)
        slot_number = self._box_slot_number(box, withdraw_call.slot_index)
        # The slots after the withdrawn one shift down.
        return box.elements.pop(slot_number).read()

    def _evaluate_UnaryOperation(self, unary_operation):
        operand_value = self._evaluate(unary_operation.operand)
        if unary_operation.operator == "!":
            return Value("bool", not operand_value.raw_value, operand_value.poke_types)
        return Value(operand_value.datatype, -operand_value.raw_value, operand_value.poke_types)

    def _evaluate_BinaryOperation(self, binary_operation):
        # Both sides are always evaluated, also for && and ||: the result's
        # Pokemon type depends on both operands, so neither can be skipped.
        left_value = self._evaluate(binary_operation.left_operand)
        right_value = self._evaluate(binary_operation.right_operand)
        return self._apply_binary_operator(binary_operation, left_value, right_value)

    def _apply_binary_operator(self, binary_operation, left_value, right_value):
        operator = binary_operation.operator
        # Every binary operator is a battle: the right operand attacks the left one.
        multiplier = effectiveness(right_value.poke_types, left_value.poke_types)
        attacker_text = self._combatant_text(binary_operation.right_operand)
        defender_text = self._combatant_text(binary_operation.left_operand)

        if binary_operation.is_type_comparison:
            # Values are skipped completely; the multiplier alone decides Hit or Miss.
            is_hit_for, type_on_hit, type_on_miss = TYPE_OPERATOR_RULES[operator]
            is_hit = is_hit_for(multiplier)
            type_owner = type_on_hit if is_hit else type_on_miss
            result_types = right_value.poke_types if type_owner == ATTACKER else left_value.poke_types
            self._narrate_battle(
                attacker_text, right_value.poke_types, defender_text, left_value.poke_types, multiplier,
                aftermath=(f"{format_expression(binary_operation)} is a "
                           f"{'Hit' if is_hit else 'Miss'} [{format_poke_types(result_types)}]."),
            )
            return Value("bool", is_hit, result_types)

        # Normal operators: the result takes the attacker's type only on
        # super-effective damage, otherwise the defender's.
        if multiplier > 1:
            result_types = right_value.poke_types
            aftermath = f"The result takes [{format_poke_types(result_types)}]."
        else:
            result_types = left_value.poke_types
            aftermath = ""
        self._narrate_battle(
            attacker_text, right_value.poke_types, defender_text, left_value.poke_types, multiplier, aftermath)

        left_raw, right_raw = left_value.raw_value, right_value.raw_value
        if operator == "&&":
            return Value("bool", left_raw and right_raw, result_types)
        if operator == "||":
            return Value("bool", left_raw or right_raw, result_types)
        if operator in COMPARISON_FUNCTIONS:
            return Value("bool", COMPARISON_FUNCTIONS[operator](left_raw, right_raw), result_types)

        result_raw = self._calculate(binary_operation, left_value.datatype, left_raw, right_raw)
        return Value(left_value.datatype, result_raw, result_types)

    def _calculate(self, binary_operation, datatype, left_raw, right_raw):
        """+ - * / % ** on two values of the same datatype (int, float, or string for +)."""
        operator = binary_operation.operator
        error_position = binary_operation.operator_position
        try:
            if operator == "+":
                result = left_raw + right_raw      # also string concatenation
            elif operator == "-":
                result = left_raw - right_raw
            elif operator == "*":
                result = left_raw * right_raw
            elif operator == "/":
                if right_raw == 0:
                    raise PokeRuntimeError("cannot divide by zero", error_position)
                # int / int stays an int and rounds down, like to_int() does.
                result = left_raw // right_raw if datatype == "int" else left_raw / right_raw
            elif operator == "%":
                if right_raw == 0:
                    raise PokeRuntimeError("cannot take the remainder of a division by zero", error_position)
                result = left_raw % right_raw
            else:
                if datatype == "int" and right_raw < 0:
                    raise PokeRuntimeError(
                        "cannot raise an int to a negative power (the result would not be an int); "
                        "convert both sides with to_float() first",
                        error_position,
                    )
                result = left_raw ** right_raw
        except (OverflowError, ZeroDivisionError):
            raise PokeRuntimeError(f"the result of '{operator}' is too large to store", error_position) from None

        if datatype == "float" and (isinstance(result, complex) or not math.isfinite(result)):
            raise PokeRuntimeError(f"the result of '{operator}' is not a number a float can store", error_position)
        return result


# ----------------------------------------------------------------------
# public entry point and command line
# ----------------------------------------------------------------------

def run_source(source_text, read_input_line=input, write_output_line=print, verbose=False):
    """Lex, parse, check and run a program.

    Everything the program prints, and any error, goes through write_output_line.
    verbose=True also prints a line of battle text for every type battle.
    Returns the exit code: 0 when the program ran to the end, 1 after any error.
    """
    try:
        program = parse_source(source_text)
    except (PokeLexicalErrors, PokeSyntaxError) as front_end_failure:
        write_output_line(str(front_end_failure))
        return 1

    lexer_tokens, _lexical_errors = tokenize(source_text)
    semantic_errors = analyze(program, lexer_tokens)
    if semantic_errors:
        for semantic_error in semantic_errors:
            write_output_line(str(semantic_error))
        return 1

    interpreter = Interpreter(read_input_line, write_output_line, verbose)
    sys.setrecursionlimit(max(sys.getrecursionlimit(), PYTHON_RECURSION_LIMIT))
    try:
        interpreter.run(program)
    except PokeRuntimeError as runtime_error:
        write_output_line(str(runtime_error))
        return 1
    except RecursionError:
        write_output_line("RUNTIME ERROR: the program is nested too deeply to run")
        return 1
    return 0


def main():
    arguments = sys.argv[1:]
    verbose = "--verbose" in arguments
    source_paths = [argument for argument in arguments if argument != "--verbose"]
    if len(source_paths) != 1 or source_paths[0].startswith("--"):
        print("usage: python interpreter.py <source file> [--verbose]")
        sys.exit(2)
    source_text = Path(source_paths[0]).read_text(encoding="utf-8")

    def write_output_line(text):
        print(text, flush=True)

    try:
        sys.exit(run_source(source_text, write_output_line=write_output_line, verbose=verbose))
    except KeyboardInterrupt:
        print("\nbattle interrupted")
        sys.exit(130)


if __name__ == "__main__":
    main()
