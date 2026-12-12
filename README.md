# Pokemon-type language interpreter
## Run in an IDE:
```
python ide.py
```
Runs on browser.

## Run in terminal:
```
python interpreter.py program.poke      run a program
python interpreter.py program.poke --verbose    also narrate every type battle
python run_examples.py                  run all 79 examples from the rules sheet
```

Needs `lark` (already used by parser.py): `pip install lark`.

## --verbose

Prints one line per type battle, before the result is used. Neutral hits get no
flavor text. A temporary result has no name, so it fights as its expression.

```
bulbasaur [grass/poison] hits to_change [water], it's super effective! to_change's type has changed to [grass/poison].
charmander [fire] hits snorlax [normal].
(talonflame + increment) [flying/fire] hits talonflame [flying/fire], it's not very effective... talonflame is not changed.
squirtle [water] hits bulbasaur [grass/poison], it's not very effective... bulbasaur @> squirtle is a Hit [grass/poison].
```

Literals and catch() have no Pokemon type, so they never battle and print nothing.

## Files

| File | What it does |
| --- | --- |
| `lexer.py`, `parser.py`, `poke_ast.py`, `pokelang.lark`, `pokelang.ebnf` | Yours, unchanged |
| `semantic.py` | Everything the sheet calls SEMANTIC ERROR, checked before the program runs |
| `interpreter.py` | Runs the checked AST; everything the sheet calls RUNTIME ERROR |
| `type_chart.py` | The 18-type chart and the effectiveness multiplier |
| `expression_text.py` | Rebuilds an expression as text for error messages (`'talonflame + increment'`) |
| `run_examples.py`, `examples/` | Every "Terminal screen" on the sheet as a runnable test |

Datatypes never change after a declaration, so they are checked in `semantic.py`.
Pokemon types can change on every assignment, so type battles are decided in
`interpreter.py` while the program runs.

## Where the examples differ from the sheet

Each of these has a `.note` file next to it in `examples/`.

| Example | Sheet shows | Interpreter prints | Why |
| --- | --- | --- | --- |
| 13 while (not working) | only the RUNTIME ERROR | `flying/fire: 663`, then the error | `cry(talonflame)` on line 14 runs before the failing `+=` on line 15 |
| 46 `shuppet == snorlax` | `normal: Hit` | `ghost: Hit` | The sheet's own comment says the defender's type is taken; the defender is shuppet (ghost) |
| 52 `squirtle \|\| bulbasaur` | `grass: Hit` | `grass/poison: Hit` | bulbasaur is grass/poison; everywhere else the whole dual type is taken |
| 44 cast chaining | no `;` after `"4"` | `;` added | As written it is a syntax error |

## Decisions the sheet does not spell out

1. Datatypes must match exactly. `int` and `float` do not mix in one operator; convert with `to_int()` / `to_float()`.
2. `int / int` stays an int and rounds down, the same direction as `to_int()`.
3. `&&` and `||` always evaluate both sides. The result's Pokemon type depends on both operands, so neither can be skipped.
4. Variables live until the end of the `{ }` they are declared in. Declaring the same name twice in one block is an error; an inner block may reuse an outer name.
5. A move can be called above its definition.
6. Besides declarations, a bare literal is accepted as a box index and as a grind bound (the sheet says so), and both of those also accept any int expression. `-3` counts as a literal.
7. `name = catch();` on an existing string variable changes the text and keeps the variable's Pokemon type, since catch() has no type to attack with.
8. `<  <=  >  >=` work on int, float, unown and string (alphabetical order), not on bool. `==` and `!=` work on any two values of the same datatype.
9. The `@` operators accept any datatypes on either side; only the Pokemon types are compared.
10. All semantic errors are reported in one run, in source order, like lexer.py does for lexical errors.
11. A move nested more than 500 calls deep is stopped with a RUNTIME ERROR instead of crashing Python.

## Three columns that are not in the AST

The sheet points `dual type cannot repeat the same type` at the second type,
`grind counter must be int` at the datatype, and `can reach its end without a
recall` at the move's closing `}`. `poke_ast.py` only stores where a node
starts, so `semantic.py` looks those three positions up in the token list
(`TokenLocator`) rather than changing the parser or the AST.
