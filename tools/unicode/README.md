# Unicode's tables

[`tables.py`](tables.py) writes the arrays in [`core`'s `third_party/unicode`](../../rattle/library/core/src/third_party/unicode): the properties of each character, and its other case. It takes them from what Rust's library answers, so `core` agrees with the `rustc` that you run it with. Python 3.10 and that `rustc` are enough.

```sh
python3 tools/unicode/tables.py --check    # are the two files what this rustc gives?
python3 tools/unicode/tables.py            # write the two files
```

`--check` compares these two files and nothing else: `UNICODE_VERSION`, say, may still be the old one. It fails if an array isn't written the way the script knows, and so does the script without it, before it writes a file.

After an update:

1. Put the three counts that it prints into [`Properties.antt`](../../rattle/library/core/proofs/Values/Text/Char/Properties.antt). The proof refuses a table with other ones.
2. Change `UNICODE_VERSION` in [`char.rt`](../../rattle/library/third_party/rust/core/src/char.rt), and the version in [`NOTICE`](../../rattle/NOTICE).
3. Write the expected output of `rattle/tests/library/text/unicode.rt` and `escapes.rt` anew, with the same `rustc` (without their line `#![dialect(Rust)]`, which it refuses), and that of `renamed/names.rs`, which prints the version.

If a table has more blocks than its type can number, the script says so and stops. The type is then to be changed by hand, as `ROW_OF`'s was for Unicode 18.

It also stops if another character than U+0130 has a lowercase longer than one character. The tables have no place for that: `to_lowercase` in `core`'s [`char/unicode.rt`](../../rattle/library/core/src/char/unicode.rt) does U+0130 by hand.

Six characters look wrong next to the files of Unicode, and are right. They come out by themselves, since the script asks Rust:

- U+115F, U+1160, U+3164 and U+FFA0 are letters, and `Debug` escapes them. They fill a place in Hangul and show nothing, so Unicode has them among its `Default_Ignorable_Code_Point`s, and Rust escapes those.
- U+FF9E and U+FF9F extend the character before them, and `Debug` doesn't escape them. Rust's `escape_debug` names these two as exceptions.

[`characters.rs`](characters.rs) is the program that asks the library. `test_tables.py` needs no `rustc`: it takes the characters back out of the committed tables, and wants the same tables from them.
