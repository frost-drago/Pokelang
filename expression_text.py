"""Turns an expression node back into source-like text.

Error messages on the rules sheet quote the expression that caused them:

    cannot assign 'add_two(charmander, bulbasaur)' (fire) to 'display' (water)
    cannot assign 'talonflame + increment' (flying/fire) to 'talonflame' ...

The second one never appears in the source ("talonflame += increment" does),
so the text is rebuilt from the AST instead of sliced out of the file.
Parentheses are not stored in the AST; they are put back only where the
precedence of the operators needs them.
"""

from poke_ast import (
    BinaryOperation, CastCall, CatchCall, CountCall, Literal, MoveCall,
    SameTypeCall, UnaryOperation, VariableReference, WithdrawCall,
)

# Higher number = binds tighter. Mirrors the "expressions" section of the grammar.
PRECEDENCE_LOGIC_OR = 1
PRECEDENCE_LOGIC_AND = 2
PRECEDENCE_COMPARISON = 3
PRECEDENCE_ADDITIVE = 4
PRECEDENCE_MULTIPLICATIVE = 5
PRECEDENCE_UNARY = 6
PRECEDENCE_POWER = 7
PRECEDENCE_PRIMARY = 8

BINARY_OPERATOR_PRECEDENCE = {
    "||": PRECEDENCE_LOGIC_OR,
    "&&": PRECEDENCE_LOGIC_AND,
    "==": PRECEDENCE_COMPARISON, "!=": PRECEDENCE_COMPARISON,
    "<": PRECEDENCE_COMPARISON, "<=": PRECEDENCE_COMPARISON,
    ">": PRECEDENCE_COMPARISON, ">=": PRECEDENCE_COMPARISON,
    "@==": PRECEDENCE_COMPARISON, "@!=": PRECEDENCE_COMPARISON,
    "@<": PRECEDENCE_COMPARISON, "@<=": PRECEDENCE_COMPARISON,
    "@>": PRECEDENCE_COMPARISON, "@>=": PRECEDENCE_COMPARISON,
    "+": PRECEDENCE_ADDITIVE, "-": PRECEDENCE_ADDITIVE,
    "*": PRECEDENCE_MULTIPLICATIVE, "/": PRECEDENCE_MULTIPLICATIVE,
    "%": PRECEDENCE_MULTIPLICATIVE,
    "**": PRECEDENCE_POWER,
}


def precedence_of(expression):
    if isinstance(expression, BinaryOperation):
        return BINARY_OPERATOR_PRECEDENCE[expression.operator]
    if isinstance(expression, UnaryOperation):
        return PRECEDENCE_UNARY
    return PRECEDENCE_PRIMARY


def format_expression(expression):
    """Return the expression as it would be written in a .poke file."""
    if isinstance(expression, Literal):
        return expression.lexeme
    if isinstance(expression, VariableReference):
        if expression.index is None:
            return expression.name
        return f"{expression.name}[{format_expression(expression.index)}]"
    if isinstance(expression, MoveCall):
        argument_texts = ", ".join(format_expression(argument) for argument in expression.arguments)
        return f"{expression.move_name}({argument_texts})"
    if isinstance(expression, CatchCall):
        return "catch()"
    if isinstance(expression, CastCall):
        return f"{expression.cast_name}({format_expression(expression.argument)})"
    if isinstance(expression, SameTypeCall):
        return (f"same_type({format_expression(expression.first_argument)}, "
                f"{format_expression(expression.second_argument)})")
    if isinstance(expression, CountCall):
        return f"count({expression.box_name})"
    if isinstance(expression, WithdrawCall):
        return f"withdraw({expression.box_name}, {format_expression(expression.slot_index)})"
    if isinstance(expression, UnaryOperation):
        return expression.operator + _format_operand(expression.operand, PRECEDENCE_UNARY)
    if isinstance(expression, BinaryOperation):
        return _format_binary_operation(expression)
    raise TypeError(f"not an expression node: {type(expression).__name__}")


def _format_operand(operand, minimum_precedence):
    """Wrap the operand in () when it binds looser than its surroundings allow."""
    operand_text = format_expression(operand)
    if precedence_of(operand) < minimum_precedence:
        return f"({operand_text})"
    return operand_text


def _format_binary_operation(expression):
    operator_precedence = BINARY_OPERATOR_PRECEDENCE[expression.operator]
    if expression.operator == "**":
        # power = primary [ "**" unary ]: the base must be a primary,
        # the exponent may be anything from unary upwards.
        left_text = _format_operand(expression.left_operand, PRECEDENCE_PRIMARY)
        right_text = _format_operand(expression.right_operand, PRECEDENCE_UNARY)
    else:
        # Left-associative: "a - b - c" is ((a - b) - c), so only the right
        # side needs () when it has the same precedence.
        left_text = _format_operand(expression.left_operand, operator_precedence)
        right_text = _format_operand(expression.right_operand, operator_precedence + 1)
    return f"{left_text} {expression.operator} {right_text}"
