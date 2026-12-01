# Desktop save format v1

This is a new local format, **not a Switch, PS4 or network wire format**. Start
with an empty desktop save directory. Do not open, import, merge, or overwrite
console saves. Do not reuse a legacy-build save directory. Use a new folder
with `D3_SAVE_DIR`; the desktop host owns its version marker.

**Frozen contract:** `tools/desktop-save-v1/*.proto` records explicit field
numbers, presence, wire types and defaults; `tools/desktop_save.py` records
every attribute name, scope and key. Changing an existing assignment breaks
desktop saves. Never renumber or recycle keys/tags, silently change their
meaning, or move fields between messages/scopes. Add compatible optional
fields at unused numbers; incompatible changes require a new format version and
a separately tested desktop migration. The `version` inside game messages
belongs to the game's own save/version logic, not the desktop folder marker.

* For an attribute, the lower 12 bits of a FastAttribKey select the saved
  key. The upper 20 bits preserve its parameter. There are ten account-wide
  keys (`0x101…0x10a`), thirteen partition keys (`0x201…0x20d`) and 27
  hero keys (`0x050…0x06a`). Account-all is the union of the two account
  scopes, **with identical key numbers**, not a separate mapping. Hero
  level is 0x050 because character creation writes that key directly.
* Hero inventory is an item list; skills/runes and traits are in saved data,
  quests and reward history on the hero; account partitions carry currency and
  paragon progression; the account's console-data achievement snapshot holds
  awards and criteria. The field types and cardinalities are defined in the
  schemas, not duplicated in this document.
* The bindings also provide in-process message interfaces used by the game.
  They do not implement console save import or external network services.
  Achievement *static data* is different: the PS4 `.achu` is a read-only game
  asset, so that reader must use its real wire format rather than desktop tags.
* Public `protoc` **2.6.0** builds the clean schemas. The Hydra adaptation
  changes the generated C++ interfaces and initialization for the bundled
  library; selected embedded message objects have an asserted native-size
  envelope. These C++-only reserves add no serialized fields. Generated
  C++ is local output, never tracked. The legacy descriptor route remains
  separate and must not seed the new bootstrap.

## Checking the format

Set `D3_PROTOC` to a local public 2.6.0 compiler and run
`python3 -m unittest discover -s tools -p test_desktop_save.py -v`.
The test compiles the schemas and reopens synthetic hero/account records in
fresh processes from an empty directory. It checks pinned fixture digests,
the mapping contract, and samples for equipment, skills, quests, achievements,
large currency values and paragon. This is a **wire-format** test, not a
gameplay test. Caller compilation and the entire native save cycle remain
separate acceptance gates. In a working desktop build, create and play a hero,
record actual inventory, skills/runes, quest state, achievements, gold and
paragon; save, terminate the process, restart with the same folder, and
compare each value. Do not use an existing save to perform this check.
