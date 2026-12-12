import CoveyFormal
import Lean

/-!
`lake env lean Check.lean`, from `formal/` (scripts/formal_check.py runs it, and so does CI's Formal models workflow):
what `lake build` does not check.

* The axioms every theorem and definition of the library rests on: Lean's three standard ones at most. `sorry` shows as
  `sorryAx`, `native_decide` as `Lean.ofReduceBool` (it trusts the compiler), an axiom of our own as itself.
* The models' bounded explorations find what formal/README.md says they find: nothing where a promise holds, and the
  known counterexamples, as short as they were. A model that no longer finds a counterexample it should has stopped
  describing the danger the code guards against, and fails here too.

Any line of `error:` fails the run (exit code 1).
-/

open Lean Elab Command CoveyFormal

/-- The axioms a proof may rest on. -/
def allowedAxioms : List Name := [``propext, ``Quot.sound, ``Classical.choice]

#eval show CommandElabM Unit from do
  let env ← getEnv
  let ours := env.constants.map₁.fold (init := #[]) fun acc name _ =>
    match env.getModuleIdxFor? name with
    | some idx => if (`CoveyFormal).isPrefixOf env.header.moduleNames[idx.toNat]! then acc.push name else acc
    | none => acc
  let mut bad := #[]
  let mut theorems := 0
  for name in ours.qsort Name.lt do
    if (← getConstInfo name) matches .thmInfo _ then theorems := theorems + 1
    let extra := (← collectAxioms name).filter (!allowedAxioms.contains ·)
    unless extra.isEmpty do bad := bad.push s!"{name}: {extra}"
  if theorems == 0 then throwError "no theorem of CoveyFormal found: is the library built?"
  unless bad.isEmpty do
    throwError "these rest on more than {allowedAxioms}:\n{"\n".intercalate bad.toList}"
  logInfo m!"axioms: {ours.size} constants ({theorems} theorems) rest on {allowedAxioms} at most"

/-- One exploration and what it must find: `none`, nothing within its bound; `some k`, a counterexample of `k` steps. -/
def expect {σ : Type} (name : String) (found : Option (List String × σ) × Nat) (want : Option Nat) : IO Unit :=
  match found, want with
  | (none, n), none => IO.println s!"ok  {name}: no counterexample ({n} states)"
  | (some (path, _), _), some k =>
    if path.length == k then IO.println s!"ok  {name}: the known {k}-step counterexample"
    else throw <| IO.userError (s!"{name}: a {path.length}-step counterexample, the known one has {k} steps:\n  " ++
      "\n  ".intercalate path)
  | (some (path, _), _), none => throw <| IO.userError (s!"{name}: COUNTEREXAMPLE\n  " ++ "\n  ".intercalate path)
  | (none, n), some k => throw <| IO.userError
      s!"{name}: the known {k}-step counterexample is gone ({n} states): the model no longer shows the danger"

/-! ## Inbound claim (formal/CoveyFormal/Inbound.lean) -/

open Inbound in
#eval do
  expect "one routing at a time (Linux)" (check {} oneRouting) none
  expect "one routing at a time (no /proc start time, macOS)" (check { procStart := false } oneRouting) none
  -- An older release's bare marker taken over while it routes: only when two releases take in messages at once.
  expect "one routing at a time, an older release overlapping" (check { legacy := true } oneRouting) (some 2)
  expect "effect once, every route a job record" (check { effects := [.job] } onceEffect) none
  expect "effect once, every route a keyed record" (check { effects := [.keyed] } onceEffect) none
  expect "effect once, two routes: a supplement, then a new turn" (check { effects := [.job, .keyed] } onceEffect) none
  -- The ledger before the marker named the supplement's topic: the counterexample this model found in the code.
  expect "effect once, two routes, the supplement not named"
    (check { effects := [.job, .keyed], named := false } onceEffect) (some 5)
  -- Why every route must write a job record or a record keyed by the message id.
  expect "effect once, an effect recorded nowhere, routing raises"
    (check { effects := [.apart], crashes := false } onceEffect) (some 5)
  expect "effect once, an effect recorded nowhere, the process dies"
    (check { effects := [.apart], raises := false } onceEffect) (some 5)

/-! ## Dispatch (formal/CoveyFormal/Scheduler.lean) -/

open Scheduler in
#eval do
  expect "dispatch rules" (qcheck mixed queueOk 18) none
  expect "no stall" (qcheck mixed (fun s => !stalls s) 18) none
  expect "nothing runs while its topic waits for an answer" (qcheck mixed (fun s => !runsWhileWaiting s) 18) none
  expect "dispatch rules, a question from outside the topic's turns"
    (qcheck { mixed with outsideAsks := 1 } queueOk 18) none
  -- A question that comes up outside the topic's own turns, outside the lock: an interleaving the design allows.
  expect "nothing runs while waiting, a question from outside the topic's turns"
    (qcheck { mixed with outsideAsks := 1 } (fun s => !runsWhileWaiting s) 18) (some 5)

/-! ## The web page's optimistic operations (formal/CoveyFormal/WebOps.lean) -/

open WebOps in
#eval do
  expect "a verdict once given stays on the page" (check step) none
  -- Before every caller went through nextPhase: the outbox row said done, then the POST's late reply set waiting again
  -- (as short: a rejection read from the outbox, then the receipt's wait ran out and drew it again).
  expect "a verdict once given stays on the page, each caller writing its own phase" (check stepBefore) (some 2)
