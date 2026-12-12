# Pokemon-type language: LALR(1) parser

```
source text --lexer.py--> tokens --LALR(1) (Lark)--> parse tree --AstBuilder--> AST
```

## Files

| File | What it is |
|---|---|
| `lexer.py` | The hand-written lexer, unchanged. |
| `pokelang.lark` | The grammar: `pokelang.ebnf` written out for an LR generator, plus the dangling-`flee` rewrite. |
| `parser.py` | Feeds `lexer.py` tokens to Lark, turns the parse tree into the AST, formats syntax errors, dumps the parse table. |
| `poke_ast.py` | AST node dataclasses. Every node has a `position` (line, column). |
| `test_poke_parser.py` | 43 tests built from the rules sheet. |
| `examples/` | Small programs to try. |

## Running it

```
pip install -r requirements.txt
python poke_parser.py examples/starters.poke           # print the AST
python poke_parser.py examples/starters.poke --tree    # also print Lark's raw parse tree
python poke_parser.py --table lalr_table.csv           # dump the LALR(1) ACTION/GOTO table
python -m unittest -v                                  # run the tests
```

## Decisions worth knowing

- **Zero conflicts, enforced.** The table is built with `strict=True`, so any shift/reduce or reduce/reduce conflict makes building the parser fail. Lark is never allowed to silently pick an action. Current table: 275 states.
- **Dangling `flee`.** The EBNF as written has 4 shift/reduce conflicts on `flee`/`reencounter`. The grammar splits statements into *matched* (every `encounter` already has its `flee`) and *unmatched*. That encodes "attach to the nearest unmatched encounter" with no conflicts. The language accepted is unchanged.
- **One AST node per encounter chain.** `encounter … reencounter … reencounter … flee …` becomes one `EncounterStatement` with a list of branches and an optional `flee_body`. The matched/unmatched split does not leak into the AST.
- **Lexical errors stop the run before parsing.** All of them are reported, not just the first. The parser itself stops at the first syntax error, as on the rules sheet.
- **Syntax error messages** use the sheet's format, built from the LALR state's expected tokens:
  `SYNTAX ERROR line 6, column 22: expected ')' but got '/'`.
- **The table dump** uses Lark's internal BNF, so `x*` and `[x]` show up as helper rules such as `__program_star_0`.

## Left for the semantic pass

The parser checks shape only. Everything the sheet labels SEMANTIC ERROR or RUNTIME ERROR still parses: there are 23 such sheet examples in the tests, and all of them parse. Examples include literals outside declarations, `catch()` placement, `tera` once/not in loops/not in moves, `run_away`/`pass_turn` only in loops, `recall` only in moves, one `battle()`, and only moves outside `battle()`.

When the literals rule lands, the sheet itself uses literals in grind bounds (`1 to 3`), box slots (`starters[0]`) and `withdraw(team, 0)`. Also, `-3` reaches the AST as `UnaryOperation("-", Literal(3))`.
