"""Tests for parser.py, built from the examples on the language rules sheet.

Run with:  python -m unittest -v
"""

import os
import tempfile
import unittest

from poke_ast import (
    BinaryOperation, Block, BoxDeclaration, CallStatement, CryStatement,
    EncounterStatement, GrindBoxStatement, GrindRangeStatement, Literal,
    MoveDefinition, BattleDefinition, Program, UnaryOperation,
    VariableDeclaration, VariableReference, WhileStandingStatement,
)
from parser import PokeLexicalErrors, PokeSyntaxError, dump_parse_table, parse_source


def describe_expression(expression):
    """Fully parenthesised text of an expression, for checking precedence."""
    if isinstance(expression, BinaryOperation):
        return f"({describe_expression(expression.left_operand)} {expression.operator} " \
               f"{describe_expression(expression.right_operand)})"
    if isinstance(expression, UnaryOperation):
        return f"({expression.operator}{describe_expression(expression.operand)})"
    if isinstance(expression, VariableReference):
        return expression.name
    if isinstance(expression, Literal):
        return expression.lexeme
    raise AssertionError(f"unexpected expression node {expression!r}")


def first_cry_value(source_text):
    program = parse_source(source_text)
    cry_statement = program.items[0]
    assert isinstance(cry_statement, CryStatement), cry_statement
    return cry_statement.value


# Programs the rules sheet marks as "working". All must parse.
SHEET_WORKING_PROGRAMS = {
    "assignment": '''
        grass/poison int bulbasaur = 1;
        fire float charmander = 4.0;
        water unown squirtle = 's';
        electric string pikachu = "Pika!";
        normal bool snorlax = Miss;
        cry(bulbasaur); cry(charmander); cry(squirtle); cry(pikachu); cry(snorlax);
    ''',
    "math hierarchy": '''
        grass/poison int bulbasaur = 1; fire int charmander = 4; water int squirtle = 7;
        cry(bulbasaur + charmander * squirtle);
        cry(snorlax % charmander); cry(diglett - pikachu);
        grass int x = a + b;
    ''',
    "string concatenation": '''
        water string squirtle = "AAA"; grass string chikorita = "BBB"; fire string charmander = "CCC";
        cry(squirtle + chikorita + charmander);
    ''',
    "catch and casts": '''
        fighting string my_name = catch();
        normal string greeting = "Hello, ";
        cry(greeting + my_name);
        fighting int my_number = to_int(input_number);
        normal string valid = to_string(to_int(to_float(to_string(to_int(number)))));
    ''',
    "same_type": '''
        water/ground int poke_1 = 1; ground/water bool poke_2 = Hit; water int poke_3 = 3;
        cry(same_type(poke_1, poke_2)); cry(same_type(poke_1, poke_3));
    ''',
    "comparisons": '''
        cry(bulbasaur > squirtle); cry(shuppet == snorlax);
        cry(bulbasaur @> squirtle); cry(snorlax @< machop); cry(machop @> snorlax);
        cry(shuppet @== shuppet); cry(shuppet @< shuppet); cry(sableye @== sableye);
    ''',
    "branching": '''
        fire int charmander = 4; water int squirtle = 7;
        normal string charmander_wins = "Charmander is bigger";
        encounter (charmander > squirtle)
        {
          cry(charmander_wins);
        }
        reencounter (charmander == squirtle)
        {
          cry(tie);
        }
        flee
        {
          cry(squirtle_wins);
        }
        encounter (snorlax @< machop) { cry(snorlax); }
        encounter (shuppet @< shuppet) { cry(shuppet); }
    ''',
    "while with run_away and pass_turn": '''
        while_standing (turn <= last_turn)
        {
          encounter (turn == teleport_turn)
          {
            cry(abra);
            run_away;
          }
          cry(turn);
          turn += one;
        }
        while_standing (turn < last_turn)
        {
          turn += one;
          encounter (turn % two == zero)
          {
            pass_turn;
          }
          cry(turn);
        }
        while_standing (chikorita @> squirtle) { cry(chikorita); chikorita += charmander; }
    ''',
    "grind": '''
        grind (fire int level = 1 to 3) { cry(level); }
        grind (water int level = start_level to evolve_level)
        {
          cry(level);
          encounter (level == evolve_level) { cry(gyarados); }
          flee { cry(magikarp); }
        }
        grind (int member in starters) { cry(member); }
        grind (electric/steel int debuffs = -3 to 0) { cry(debuffs); }
    ''',
    "box": '''
        box int starters = [bulbasaur, charmander];
        box string nicknames = [];
        cry(starters); cry(nicknames);
        cry(starters[1]); cry(starters[zero]);
        deposit(starters, squirtle);
        starters[0] = charmander;
        grass int partner = withdraw(starters, 1);
        cry(count(team));
        while_standing (count(team) > zero) { cry(withdraw(team, 0)); }
    ''',
    "logic": '''
        cry(charmander && squirtle); cry(charmander || squirtle); cry(!squirtle);
        cry(charmander || bulbasaur && squirtle);
        encounter (snorlax_hp < red_hp && asleep) { cry(caught); }
    ''',
    "tera": '''
        tera(charmander, dragon);
        while_standing (charmander < limit) { cry(charmander); charmander += one; }
    ''',
    "moves": '''
        int move add_two (int num_1, int num_2)
        {
          grass int result = num_1 + num_2;
          recall result;
        }
        none move level_up (int pokemon, int amount)
        {
          pokemon += amount;
          cry(pokemon);
        }
        int move factorial (int number, int one)
        {
          encounter (number <= one)
          {
            recall one;
          }
          recall number * factorial(number - one, one);
        }
        none move use_potion (int hp, int max_hp)
        {
          encounter (hp >= max_hp)
          {
            recall;
          }
          cry(hp);
        }
        level_up(dratini, one);
        cry(factorial(four, one));
    ''',
    "battle": '''
        int move add_two (int num_1, int num_2)
        {
          recall num_1 + num_2;
        }

        battle()
        {
          fire int charmander = 4;
          grass/poison int bulbasaur = 1;
          cry(add_two(charmander, bulbasaur));
        }
    ''',
}

# Programs the sheet marks as SEMANTIC ERROR or RUNTIME ERROR. Those are
# checked after parsing, so every one of these must parse.
SHEET_SEMANTIC_OR_RUNTIME_ERROR_PROGRAMS = {
    "dual type repeats itself": "grass/grass int sample = 1;",
    "wrong datatype": 'electric int sample = "Pika!";',
    "not very effective assignment": "grass/poison int bulbasaur = 1; fire int to_change = bulbasaur;",
    "literal as operand": "fire int charmander = 4; cry(charmander * 2);",
    "catch as argument": "fighting int my_number = to_int(catch());",
    "non-bool encounter condition": "normal int snorlax = 143; encounter (snorlax) { cry(snorlax); }",
    "literal in condition": 'electric string pikachu = "Pika!"; encounter (Hit) { cry(pikachu); }',
    "run_away outside a loop": "encounter (wild_battle) { run_away; }",
    "assigning the grind counter": "grind (dragon int level = 1 to 3) { level += rare_candy; }",
    "float grind counter": "grind (fire float level = 1 to 3) { cry(level); }",
    "wrong box element": 'box int starters = [charmander, pikachu];',
    "box slot out of range": "box int starters = [charmander]; cry(starters[1]);",
    "&& on an int": "cry(charmander && snorlax);",
    "literal in logic": "cry(!Miss || charmander);",
    "tera twice": "tera(charmander, dragon); tera(squirtle, ice);",
    "tera inside grind": "grind (normal int turn = 1 to 3) { tera(charmander, dragon); }",
    "recall on one branch only": "int move bigger (int num_1, int num_2) { encounter (num_1 > num_2) { recall num_1; } }",
    "none move recalls a value": "none move level_up (int pokemon, int amount) { pokemon += amount; recall pokemon; }",
    "literal argument": "cry(add_two(charmander, 2));",
    "none move used as a value": "cry(level_up(dratini, one));",
    "statement outside battle": "fire int charmander = 4; battle() { cry(charmander); }",
    "two battles": 'battle() { cry(first); } battle() { cry(second); }',
    "recall inside battle": "battle() { fire int charmander = 4; recall charmander; }",
}


class SheetProgramsParse(unittest.TestCase):

    def test_working_programs_parse(self):
        for program_name, source_text in SHEET_WORKING_PROGRAMS.items():
            with self.subTest(program_name):
                self.assertIsInstance(parse_source(source_text), Program)

    def test_semantic_and_runtime_error_programs_still_parse(self):
        for program_name, source_text in SHEET_SEMANTIC_OR_RUNTIME_ERROR_PROGRAMS.items():
            with self.subTest(program_name):
                self.assertIsInstance(parse_source(source_text), Program)

    def test_empty_program(self):
        self.assertEqual(parse_source("// nothing here\n").items, [])


class SyntaxErrors(unittest.TestCase):

    def assert_syntax_error(self, source_text, expected_text):
        with self.assertRaises(PokeSyntaxError) as raised:
            parse_source(source_text)
        self.assertEqual(str(raised.exception), expected_text)

    def test_tera_dual_type_matches_the_sheet_exactly(self):
        source_text = ("// Tera example (not working):\n"
                       "// Fault: the target type must be a single type\n"
                       "\n"
                       "fire int charmander = 4;\n"
                       "\n"
                       "tera(charmander, fire/flying);\n")
        self.assert_syntax_error(source_text, "SYNTAX ERROR line 6, column 22: expected ')' but got '/'")

    def test_missing_semicolon_from_the_casting_example(self):
        source_text = ('fighting string number = "4"\n'
                       "normal string valid = to_string(number);\n")
        self.assert_syntax_error(source_text, "SYNTAX ERROR line 2, column 1: expected ';' but got 'normal'")

    def test_declaration_cannot_be_an_unbraced_body(self):
        self.assert_syntax_error("encounter (a) fire int x = y;",
                                 "SYNTAX ERROR line 1, column 15: unexpected 'fire'")

    def test_move_cannot_be_defined_inside_a_block(self):
        with self.assertRaises(PokeSyntaxError):
            parse_source("battle() { int move f () { recall; } }")

    def test_tera_is_not_an_expression(self):
        with self.assertRaises(PokeSyntaxError):
            parse_source("cry(tera(charmander, fire));")

    def test_cry_is_not_an_expression(self):
        with self.assertRaises(PokeSyntaxError):
            parse_source("fire int x = cry(y);")

    def test_trade_was_dropped(self):
        with self.assertRaises(PokeSyntaxError):
            parse_source("trade(other_file);")

    def test_unclosed_block_reports_end_of_file(self):
        with self.assertRaises(PokeSyntaxError) as raised:
            parse_source("battle()\n{\n  cry(x);\n")
        self.assertIn("end of file", str(raised.exception))
        self.assertEqual((raised.exception.line, raised.exception.column), (4, 1))

    def test_flee_without_encounter(self):
        with self.assertRaises(PokeSyntaxError):
            parse_source("cry(x); flee cry(y);")

    def test_lexical_errors_stop_before_parsing(self):
        with self.assertRaises(PokeLexicalErrors) as raised:
            parse_source("fire bool x = a & b;")
        self.assertIn("did you mean '&&'", str(raised.exception))


class EncounterStructure(unittest.TestCase):

    def test_reencounter_chain_becomes_one_statement(self):
        program = parse_source("encounter (a) cry(x); reencounter (b) cry(y); reencounter (c) { cry(z); } flee cry(w);")
        (encounter_statement,) = program.items
        self.assertIsInstance(encounter_statement, EncounterStatement)
        self.assertEqual([branch.condition.name for branch in encounter_statement.branches], ["a", "b", "c"])
        self.assertEqual([branch.position.column for branch in encounter_statement.branches], [1, 23, 47])
        self.assertIsInstance(encounter_statement.flee_body, CryStatement)

    def test_dangling_flee_attaches_to_nearest_encounter(self):
        program = parse_source("encounter (a) encounter (b) cry(x); flee cry(y);")
        (outer_encounter,) = program.items
        self.assertIsNone(outer_encounter.flee_body)
        inner_encounter = outer_encounter.branches[0].body
        self.assertIsInstance(inner_encounter, EncounterStatement)
        self.assertEqual(inner_encounter.flee_body.value.name, "y")

    def test_dangling_reencounter_attaches_to_nearest_encounter(self):
        program = parse_source("encounter (a) encounter (b) cry(x); reencounter (c) cry(y);")
        (outer_encounter,) = program.items
        self.assertEqual(len(outer_encounter.branches), 1)
        inner_encounter = outer_encounter.branches[0].body
        self.assertEqual(len(inner_encounter.branches), 2)

    def test_flee_reaches_through_an_unbraced_loop(self):
        program = parse_source("encounter (a) while_standing (b) encounter (c) cry(x); flee cry(y);")
        (outer_encounter,) = program.items
        self.assertIsNone(outer_encounter.flee_body)
        while_statement = outer_encounter.branches[0].body
        self.assertIsInstance(while_statement, WhileStandingStatement)
        self.assertEqual(while_statement.body.flee_body.value.name, "y")

    def test_braces_let_flee_attach_to_the_outer_encounter(self):
        program = parse_source("encounter (a) { encounter (b) cry(x); } flee cry(y);")
        (outer_encounter,) = program.items
        self.assertEqual(outer_encounter.flee_body.value.name, "y")
        inner_encounter = outer_encounter.branches[0].body.statements[0]
        self.assertIsNone(inner_encounter.flee_body)

    def test_flee_encounter_works_like_another_branch(self):
        program = parse_source("encounter (a) cry(x); flee encounter (b) cry(y); flee cry(z);")
        (outer_encounter,) = program.items
        self.assertIsInstance(outer_encounter.flee_body, EncounterStatement)
        self.assertEqual(outer_encounter.flee_body.flee_body.value.name, "z")


class ExpressionPrecedence(unittest.TestCase):

    def assert_grouping(self, expression_text, expected_grouping):
        self.assertEqual(describe_expression(first_cry_value(f"cry({expression_text});")), expected_grouping)

    def test_multiplication_before_addition(self):
        self.assert_grouping("bulbasaur + charmander * squirtle", "(bulbasaur + (charmander * squirtle))")

    def test_subtraction_is_left_associative(self):
        self.assert_grouping("a - b - c", "((a - b) - c)")

    def test_power_is_right_associative(self):
        self.assert_grouping("a ** b ** c", "(a ** (b ** c))")

    def test_unary_minus_is_weaker_than_power(self):
        self.assert_grouping("-a ** b", "(-(a ** b))")

    def test_power_exponent_may_be_negative(self):
        self.assert_grouping("a ** -b", "(a ** (-b))")

    def test_binary_and_unary_minus(self):
        self.assert_grouping("a - -b", "(a - (-b))")

    def test_comparison_operators_share_one_level(self):
        self.assert_grouping("a < b == c", "((a < b) == c)")

    def test_type_operators_share_the_comparison_level(self):
        self.assert_grouping("a @< b == c", "((a @< b) == c)")
        self.assert_grouping("a + b @>= c", "((a + b) @>= c)")

    def test_comparison_before_and(self):
        self.assert_grouping("snorlax_hp < red_hp && asleep", "((snorlax_hp < red_hp) && asleep)")

    def test_and_before_or(self):
        self.assert_grouping("charmander || bulbasaur && squirtle", "(charmander || (bulbasaur && squirtle))")

    def test_not_binds_tightest(self):
        self.assert_grouping("!a && b", "((!a) && b)")

    def test_parentheses_override(self):
        self.assert_grouping("(a + b) * c", "((a + b) * c)")

    def test_modulo_then_equality(self):
        self.assert_grouping("turn % two == zero", "((turn % two) == zero)")

    def test_type_comparison_flag(self):
        self.assertTrue(first_cry_value("cry(a @!= b);").is_type_comparison)
        self.assertFalse(first_cry_value("cry(a != b);").is_type_comparison)


class NodesAndPositions(unittest.TestCase):

    def test_declaration_fields(self):
        (declaration,) = parse_source("grass/poison int bulbasaur = 1;").items
        self.assertIsInstance(declaration, VariableDeclaration)
        self.assertEqual(str(declaration.poke_type), "grass/poison")
        self.assertEqual((declaration.datatype, declaration.name), ("int", "bulbasaur"))
        self.assertEqual((declaration.initial_value.literal_datatype, declaration.initial_value.value), ("int", 1))

    def test_literal_values_are_decoded(self):
        program = parse_source("water unown a = '\\n'; fire float b = 4.0; normal bool c = Hit; ice string d = \"x\\ty\";")
        decoded_values = [declaration.initial_value.value for declaration in program.items]
        self.assertEqual(decoded_values, ["\n", 4.0, True, "x\ty"])

    def test_literal_position_matches_the_sheet(self):
        # sheet: "SEMANTIC ERROR line 5, column 18: cannot use literal '2' as an operand"
        product = first_cry_value("cry(charmander * 2);")
        self.assertEqual((product.right_operand.position.line, product.right_operand.position.column), (1, 18))

    def test_operand_position_matches_the_sheet(self):
        # sheet: "SEMANTIC ERROR line 7, column 19: operand of '&&' must be bool, got int"
        conjunction = first_cry_value("cry(charmander && snorlax);")
        self.assertEqual(conjunction.right_operand.position.column, 19)
        self.assertEqual(conjunction.operator_position.column, 16)

    def test_negative_grind_bound_is_unary_minus_on_a_literal(self):
        (grind_statement,) = parse_source("grind (electric/steel int debuffs = -3 to 0) cry(debuffs);").items
        self.assertIsInstance(grind_statement, GrindRangeStatement)
        self.assertEqual(describe_expression(grind_statement.start_value), "(-3)")
        self.assertEqual(str(grind_statement.counter_poke_type), "electric/steel")

    def test_grind_over_a_box(self):
        (grind_statement,) = parse_source("grind (int member in starters) { cry(member); }").items
        self.assertIsInstance(grind_statement, GrindBoxStatement)
        self.assertEqual((grind_statement.member_datatype, grind_statement.member_name, grind_statement.box_name),
                         ("int", "member", "starters"))

    def test_box_declaration_and_slot_assignment(self):
        box_declaration, empty_box, slot_assignment, withdraw_statement = parse_source(
            "box int starters = [bulbasaur, charmander]; box string nicknames = [];"
            "starters[0] = charmander; withdraw(starters, 1);").items
        self.assertIsInstance(box_declaration, BoxDeclaration)
        self.assertEqual([element.name for element in box_declaration.elements], ["bulbasaur", "charmander"])
        self.assertEqual(empty_box.elements, [])
        self.assertEqual(slot_assignment.target.index.value, 0)
        self.assertIsInstance(withdraw_statement, CallStatement)

    def test_move_and_battle(self):
        move_definition, battle_definition = parse_source(
            "none move level_up (int pokemon, int amount) { pokemon += amount; }\n"
            "battle() { level_up(dratini, one); }").items
        self.assertIsInstance(move_definition, MoveDefinition)
        self.assertEqual(move_definition.return_type, "none")
        self.assertEqual([parameter.name for parameter in move_definition.parameters], ["pokemon", "amount"])
        self.assertIsInstance(battle_definition, BattleDefinition)
        self.assertEqual((battle_definition.position.line, battle_definition.position.column), (2, 1))
        self.assertIsInstance(battle_definition.body, Block)

    def test_move_without_parameters(self):
        (move_definition,) = parse_source("none move rest () { cry(zzz); }").items
        self.assertEqual(move_definition.parameters, [])


class ParseTable(unittest.TestCase):

    def test_table_dump_is_written(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            output_path = os.path.join(temporary_directory, "table.csv")
            state_count, terminal_count, nonterminal_count = dump_parse_table(output_path)
            self.assertGreater(state_count, 0)
            self.assertTrue(os.path.getsize(output_path) > 0)


if __name__ == "__main__":
    unittest.main()
