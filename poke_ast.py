"""Abstract syntax tree for the Pokemon-type language.

The parser (poke_parser.py) builds these nodes; the semantic pass will walk
them. Every node records where it starts in the source, because every error
on the rules sheet is reported as "line X, column Y".

Nodes are plain mutable dataclasses so the semantic pass can attach its
results (resolved datatypes, Pokemon types) later.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from typing import List, Optional, Union


@dataclass
class SourcePosition:
    line: int
    column: int

    def __str__(self):
        return f"line {self.line}, column {self.column}"


@dataclass
class PokeType:
    primary_type: str
    secondary_type: Optional[str]
    position: SourcePosition

    def __str__(self):
        if self.secondary_type is None:
            return self.primary_type
        return f"{self.primary_type}/{self.secondary_type}"


# ----------------------------------------------------------------------
# expressions
# ----------------------------------------------------------------------

@dataclass
class Literal:
    literal_datatype: str          # "int", "float", "unown", "string" or "bool"
    value: object                  # decoded value: 4, 4.0, "s", "Pika!", True
    lexeme: str                    # exactly as written: 4, 4.0, 's', "Pika!", Hit
    position: SourcePosition


@dataclass
class VariableReference:
    name: str
    index: Optional["Expression"]  # starters[index]; None for a plain variable
    position: SourcePosition


@dataclass
class MoveCall:
    move_name: str
    arguments: List["Expression"]
    position: SourcePosition


@dataclass
class CatchCall:
    position: SourcePosition


@dataclass
class CastCall:
    cast_name: str                 # "to_string", "to_int" or "to_float"
    argument: "Expression"
    position: SourcePosition


@dataclass
class SameTypeCall:
    first_argument: "Expression"
    second_argument: "Expression"
    position: SourcePosition


@dataclass
class CountCall:
    box_name: str
    position: SourcePosition


@dataclass
class WithdrawCall:
    box_name: str
    slot_index: "Expression"
    position: SourcePosition


@dataclass
class UnaryOperation:
    operator: str                  # "!" or "-"
    operand: "Expression"
    position: SourcePosition       # position of the operator


@dataclass
class BinaryOperation:
    operator: str                  # "+", "**", "==", "@<", "&&", ...
    left_operand: "Expression"     # the defender, in Pokemon-type terms
    right_operand: "Expression"    # the attacker
    position: SourcePosition       # start of the left operand
    operator_position: SourcePosition

    @property
    def is_type_comparison(self):
        return self.operator.startswith("@")


Expression = Union[
    Literal, VariableReference, MoveCall, CatchCall, CastCall, SameTypeCall,
    CountCall, WithdrawCall, UnaryOperation, BinaryOperation,
]


# ----------------------------------------------------------------------
# statements
# ----------------------------------------------------------------------

@dataclass
class Block:
    statements: List["Statement"]
    position: SourcePosition


@dataclass
class VariableDeclaration:
    poke_type: PokeType
    datatype: str
    name: str
    initial_value: Expression
    position: SourcePosition


@dataclass
class BoxDeclaration:
    element_datatype: str
    name: str
    elements: List[Expression]
    position: SourcePosition


@dataclass
class AssignmentStatement:
    target: VariableReference      # a variable or a box slot
    operator: str                  # "=", "+=", "-=", "*=", "/=" or "%="
    value: Expression
    position: SourcePosition


@dataclass
class CallStatement:
    call: Union[MoveCall, WithdrawCall]
    position: SourcePosition


@dataclass
class CryStatement:
    value: Expression
    position: SourcePosition


@dataclass
class TeraStatement:
    variable_name: str
    target_poke_type: str
    position: SourcePosition


@dataclass
class DepositStatement:
    box_name: str
    value: Expression
    position: SourcePosition


@dataclass
class EncounterBranch:
    condition: Expression
    body: "Statement"
    position: SourcePosition       # the "encounter" or "reencounter" keyword


@dataclass
class EncounterStatement:
    branches: List[EncounterBranch]   # branches[0] is the encounter, the rest are reencounters
    flee_body: Optional["Statement"]
    position: SourcePosition


@dataclass
class WhileStandingStatement:
    condition: Expression
    body: "Statement"
    position: SourcePosition


@dataclass
class GrindRangeStatement:
    counter_poke_type: PokeType
    counter_datatype: str          # must be int; checked by the semantic pass
    counter_name: str
    start_value: Expression
    end_value: Expression
    body: "Statement"
    position: SourcePosition


@dataclass
class GrindBoxStatement:
    member_datatype: str
    member_name: str
    box_name: str
    body: "Statement"
    position: SourcePosition


@dataclass
class RunAwayStatement:
    position: SourcePosition


@dataclass
class PassTurnStatement:
    position: SourcePosition


@dataclass
class RecallStatement:
    value: Optional[Expression]
    position: SourcePosition


Statement = Union[
    Block, VariableDeclaration, BoxDeclaration, AssignmentStatement,
    CallStatement, CryStatement, TeraStatement, DepositStatement,
    EncounterStatement, WhileStandingStatement, GrindRangeStatement,
    GrindBoxStatement, RunAwayStatement, PassTurnStatement, RecallStatement,
]


# ----------------------------------------------------------------------
# top level
# ----------------------------------------------------------------------

@dataclass
class Parameter:
    datatype: str
    name: str
    position: SourcePosition


@dataclass
class MoveDefinition:
    return_type: str               # a datatype, or "none"
    name: str
    parameters: List[Parameter]
    body: Block
    position: SourcePosition


@dataclass
class BattleDefinition:
    body: Block
    position: SourcePosition


@dataclass
class Program:
    items: List[Union[MoveDefinition, BattleDefinition, Statement]]
    position: SourcePosition


# ----------------------------------------------------------------------
# printing
# ----------------------------------------------------------------------

def format_ast(node, indent_level=0):
    """Return a readable, indented dump of a node and everything under it."""
    indent = "  " * indent_level
    header = f"{indent}{type(node).__name__}  ({node.position})"
    output_lines = [header]
    for field in fields(node):
        if field.name == "position":
            continue
        field_value = getattr(node, field.name)
        child_indent = "  " * (indent_level + 1)
        if isinstance(field_value, (PokeType, SourcePosition)):
            output_lines.append(f"{child_indent}{field.name}: {field_value}")
        elif is_dataclass(field_value):
            output_lines.append(f"{child_indent}{field.name}:")
            output_lines.append(format_ast(field_value, indent_level + 2))
        elif isinstance(field_value, list):
            if not field_value:
                output_lines.append(f"{child_indent}{field.name}: []")
                continue
            output_lines.append(f"{child_indent}{field.name}:")
            for list_item in field_value:
                output_lines.append(format_ast(list_item, indent_level + 2))
        else:
            output_lines.append(f"{child_indent}{field.name}: {field_value!r}")
    return "\n".join(output_lines)
