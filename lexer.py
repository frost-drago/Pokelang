"""Hand-written lexer for the Pokemon-type language.

Every token class is recognised by a small deterministic finite automaton
(explicit states for numbers, quoted literals and comments) using
maximal munch: the longest possible lexeme always wins, so "**" is one
token and "<=" is one token.

Lexical errors never stop the scan. A bad lexeme becomes an ERROR token,
the problem is recorded in `errors`, and scanning continues, so several
problems can be reported in one run.

Usage:
    python lexer.py program.poke
"""

import sys
from dataclasses import dataclass
from enum import Enum, auto


class TokenKind(Enum):
    IDENTIFIER = auto()
    INT_LITERAL = auto()
    FLOAT_LITERAL = auto()
    CHAR_LITERAL = auto()
    STRING_LITERAL = auto()
    POKE_TYPE = auto()
    DATATYPE = auto()
    KEYWORD = auto()
    OPERATOR = auto()
    TYPE_OPERATOR = auto()
    SYMBOL = auto()
    END_OF_FILE = auto()
    ERROR = auto()


# Using frozenset because immutable.
POKE_TYPE_WORDS = frozenset({
    "normal", "fire", "water", "grass", "electric", "ice",
    "fighting", "poison", "ground", "flying", "psychic",
    "bug", "rock", "ghost", "dragon", "dark", "steel", "fairy",
})

# unown         = char
DATATYPE_WORDS = frozenset({"int", "float", "unown", "string", "bool"})

# For this section, ## is used for implemented, # is unimplemented
## move          = function
## recall        = return
## none          = void
## encounter     = if
## reencounter   = else if
## flee          = else
## while_standing= while
## grind         = for
## to            = range within a for loop (grind)
## in            = range within a for loop (grind)
## run_away      = break
## pass_turn     = continue
## Hit           = True
## Miss          = False
## cry           = print
## catch         = input
## battle        = main (entry point)
# trade         = import DROPPED FOR NOW, but could be used for importing other .poke files in the future
## tera          = (Pokemon type casting, but can only be used once per battle)
## same_type     = (Pokemontype checking, must be exactly the same type even with dual types)
## to_string     = cast to string
## to_int        = cast to int
## to_float      = cast to float
## box           = array
## deposit       = array.append
## withdraw      = array.pop
## count         = array.length
KEYWORD_WORDS = frozenset({
    "move", "recall", "encounter", "reencounter", "flee",
    "while_standing", "grind", "run_away", "pass_turn",
    "Hit", "Miss", "cry", "catch", "battle", "trade", "tera",
    "same_type", "to_string", "to_int", "to_float", "to", "in",
    "box", "deposit", "withdraw", "count", "none",
})

TWO_CHARACTER_OPERATORS = frozenset({
    "==", "!=", "<=", ">=", "&&", "||",
    "+=", "-=", "*=", "/=", "%=", "**"
})

# operators that start with "@" are Pokemon type operators, which are not the same as normal operators.
TWO_CHARACTER_TYPE_OPERATORS = frozenset({
    "@>", "@<"
})

THREE_CHARACTER_TYPE_OPERATORS = frozenset({
    "@>=", "@<=", "@==", "@!="
})

SINGLE_CHARACTER_OPERATORS = frozenset("=<>!+-*/%")

SYMBOL_CHARACTERS = frozenset("(){}[],;")

ESCAPE_TABLE = {
    "n": "\n",
    "t": "\t",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "0": "\0",
}

WHITESPACE_CHARACTERS = frozenset(" \t\r\n\f")

# Emulate immutability for data classes, preventing fields from being modified or deleted after the object is initialized.
@dataclass(frozen=True)
class Token:
    kind: TokenKind
    lexeme: str
    line: int
    column: int
    value: object = None  # decoded value for numeric, char and string literals

@dataclass(frozen=True)
class LexicalError:
    message: str
    line: int
    column: int

    def __str__(self):
        return f"line {self.line}, column {self.column}: {self.message}"


class NumberState(Enum):
    INTEGER = auto()
    FLOAT = auto()


def is_ascii_digit(character):
    return "0" <= character <= "9"


def is_identifier_start(character):
    return character == "_" or ("a" <= character <= "z") or ("A" <= character <= "Z")


def is_identifier_part(character):
    return is_identifier_start(character) or is_ascii_digit(character)


class Lexer:
    def __init__(self, source_text):
        self._source_text = source_text
        self._position = 0
        self._line = 1
        self._column = 1
        self._tokens = []
        self.errors = []

    # ------------------------------------------------------------------
    # character-level helpers
    # ------------------------------------------------------------------

    def _peek(self, offset=0):
        index = self._position + offset
        if index < len(self._source_text):
            return self._source_text[index]
        return ""  # empty string means end of input

    def _advance(self):
        consumed_character = self._source_text[self._position]
        self._position += 1
        if consumed_character == "\n":
            self._line += 1
            self._column = 1
        else:
            self._column += 1
        return consumed_character

    # Tokens
    def _emit(self, kind, lexeme, line, column, value=None):
        self._tokens.append(Token(kind, lexeme, line, column, value))

    # Errors
    def _report(self, message, line, column):
        self.errors.append(LexicalError(message, line, column))

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------

    def tokenize(self):
        while True:
            self._skip_whitespace_and_comments()
            if self._peek() == "":
                self._emit(TokenKind.END_OF_FILE, "", self._line, self._column)
                return self._tokens
            self._scan_one_token()

    def _skip_whitespace_and_comments(self):
        while True:
            current_character = self._peek()
            if current_character != "" and current_character in WHITESPACE_CHARACTERS:
                self._advance()
            elif current_character == "/" and self._peek(1) == "/":
                while self._peek() != "" and self._peek() != "\n":
                    self._advance()
            elif current_character == "/" and self._peek(1) == "*":
                self._skip_block_comment()
            else:
                return

    def _skip_block_comment(self):
        start_line, start_column = self._line, self._column
        self._advance()  # "/"
        self._advance()  # "*"
        while True:
            if self._peek() == "":
                self._report("unterminated block comment", start_line, start_column)
                return
            if self._peek() == "*" and self._peek(1) == "/":
                self._advance() # "*"
                self._advance() # "/"
                return
            self._advance()

    def _scan_one_token(self):
        start_line, start_column = self._line, self._column
        current_character = self._peek()

        if is_identifier_start(current_character):
            self._scan_word(start_line, start_column)
        elif is_ascii_digit(current_character):
            self._scan_number(start_line, start_column)
        elif current_character == '"' or current_character == "'": # Strings and Chars (Unowns)
            self._scan_quoted_literal(current_character, start_line, start_column)
        elif current_character == "@":
            self._scan_type_operator(start_line, start_column)
        elif current_character + self._peek(1) in TWO_CHARACTER_OPERATORS: # must peek ahead 
            lexeme = self._advance() + self._advance()
            self._emit(TokenKind.OPERATOR, lexeme, start_line, start_column)
        elif current_character in SINGLE_CHARACTER_OPERATORS:
            self._emit(TokenKind.OPERATOR, self._advance(), start_line, start_column)
        elif current_character in SYMBOL_CHARACTERS:
            self._emit(TokenKind.SYMBOL, self._advance(), start_line, start_column)
        else:
            self._scan_illegal_character(start_line, start_column)

    # ------------------------------------------------------------------
    # token classes
    # ------------------------------------------------------------------

    def _scan_word(self, start_line, start_column):
        lexeme = ""
        while self._peek() != "" and is_identifier_part(self._peek()):
            lexeme += self._advance()

        if lexeme in POKE_TYPE_WORDS:
            kind = TokenKind.POKE_TYPE
        elif lexeme in DATATYPE_WORDS:
            kind = TokenKind.DATATYPE
        elif lexeme in KEYWORD_WORDS:
            kind = TokenKind.KEYWORD
        else:
            kind = TokenKind.IDENTIFIER
        self._emit(kind, lexeme, start_line, start_column)

    def _scan_number(self, start_line, start_column):
        """DFA: INTEGER --digit--> INTEGER
                INTEGER --"." followed by digit--> FLOAT
                FLOAT --digit--> FLOAT
        A "." not followed by a digit is not consumed ("1." is INT then error).
        """
        state = NumberState.INTEGER
        lexeme = ""
        while True:
            current_character = self._peek()
            if current_character != "" and is_ascii_digit(current_character):
                lexeme += self._advance()
            elif ((state == NumberState.INTEGER) and (current_character == ".") and is_ascii_digit(self._peek(1) or "x")): # "x" is a stand-in for no next character
                lexeme += self._advance()
                state = NumberState.FLOAT
            else:
                break

        if self._peek() != "" and is_identifier_start(self._peek()):
            while self._peek() != "" and is_identifier_part(self._peek()):
                lexeme += self._advance()
            self._report(f"malformed number '{lexeme}'", start_line, start_column)
            self._emit(TokenKind.ERROR, lexeme, start_line, start_column)
        elif state == NumberState.INTEGER:
            self._emit(TokenKind.INT_LITERAL, lexeme, start_line, start_column, int(lexeme))
        else:
            self._emit(TokenKind.FLOAT_LITERAL, lexeme, start_line, start_column, float(lexeme))

    def _scan_quoted_literal(self, quote_character, start_line, start_column):
        """Scans a string ("...") or a char ('.') literal.

        DFA states: BODY, ESCAPE (after a backslash), CLOSED, BROKEN.
        A raw newline or end of input before the closing quote is an error.
        """
        literal_name = "string" if quote_character == '"' else "unown"
        start_offset = self._position
        self._advance()  # opening quote

        decoded_characters = []
        problem_message = None
        closed = False

        while True:
            current_character = self._peek()
            if current_character == "" or current_character == "\n":
                problem_message = problem_message or f"unterminated {literal_name} literal"
                break
            if current_character == quote_character:
                self._advance()
                closed = True
                break
            if current_character == "\\":
                self._advance()
                escape_character = self._peek()
                if escape_character in ESCAPE_TABLE:
                    decoded_characters.append(ESCAPE_TABLE[escape_character])
                    self._advance()
                else:
                    shown_escape = escape_character if escape_character != "" else "end of input"
                    problem_message = problem_message or f"invalid escape sequence '\\{shown_escape}'"
                    if escape_character != "" and escape_character != "\n":
                        self._advance()
                continue
            decoded_characters.append(self._advance())

        lexeme = self._source_text[start_offset:self._position]
        decoded_text = "".join(decoded_characters)

        if closed and problem_message is None and quote_character == "'" and len(decoded_text) != 1:
            problem_message = "unown literal must contain exactly one character"

        if problem_message is not None:
            self._report(problem_message, start_line, start_column)
            self._emit(TokenKind.ERROR, lexeme, start_line, start_column)
        elif quote_character == '"':
            self._emit(TokenKind.STRING_LITERAL, lexeme, start_line, start_column, decoded_text)
        else:
            self._emit(TokenKind.CHAR_LITERAL, lexeme, start_line, start_column, decoded_text)

    def _scan_illegal_character(self, start_line, start_column):
        illegal_character = self._advance()
        if illegal_character == "&":
            problem_message = "single '&' is not an operator (did you mean '&&'?)"
        elif illegal_character == "|":
            problem_message = "single '|' is not an operator (did you mean '||'?)"
        elif illegal_character == ".":
            problem_message = "stray '.' (floats need digits on both sides, like 1.5)"
        else:
            problem_message = f"illegal character {illegal_character!r}"
        self._report(problem_message, start_line, start_column)
        self._emit(TokenKind.ERROR, illegal_character, start_line, start_column)

    def _scan_type_operator(self, start_line, start_column):
        """
        Type operators: @> @>= @< @<= @== @!=
        Three-character forms are tried first so "@>=" is one token, not "@>" then "=".
        """
        two_character_candidate = self._peek() + self._peek(1)
        three_character_candidate = two_character_candidate + self._peek(2)

        if three_character_candidate in THREE_CHARACTER_TYPE_OPERATORS:
            lexeme = self._advance() + self._advance() + self._advance()
        elif two_character_candidate in TWO_CHARACTER_TYPE_OPERATORS:
            lexeme = self._advance() + self._advance()
        else:
            self._advance()  # lone "@"
            self._report(
                "stray '@' (type operators are @>, @>=, @<, @<=, @==, @!=)",
                start_line, start_column,
            )
            self._emit(TokenKind.ERROR, "@", start_line, start_column)
            return

        self._emit(TokenKind.TYPE_OPERATOR, lexeme, start_line, start_column)

def tokenize(source_text):
    """Convenience wrapper: returns (tokens, errors)."""
    lexer = Lexer(source_text)
    tokens = lexer.tokenize()
    return tokens, lexer.errors


def main():
    if len(sys.argv) != 2:
        print("usage: python lexer.py <source file>")
        sys.exit(2)
    with open(sys.argv[1], encoding="utf-8") as source_file:
        source_text = source_file.read()

    tokens, errors = tokenize(source_text)
    for token in tokens:
        print(f"{token.line:>4}:{token.column:<4} {token.kind.name:<15} {token.lexeme!r}")
    for error in errors:
        print(f"LEXICAL ERROR  {error}")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
