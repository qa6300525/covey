import CoveyFormal.Explore

/-!
# The inbound message claim

`covey/core/inbound_ledger.py`: Feishu delivers a message at least once, sometimes again after a restart, and the
marker `inbound-messages/<sha256 of the message id>` decides which delivery routes it. `claim_in_flight` publishes an
in-flight record with `claim_once`; when the marker is there already, `_classify_or_reclaim_locked` reads it under the
marker's lock and says what this delivery does (`classify` below, the same decision table as the Python
`inbound_ledger.classify`). `card_routing.py` then routes the message, calls `finish_claim` when routing returned and
`release_if_uncommitted` when it raised.

Two parts:
* `classify` and the facts about it, proved for every marker;
* a model of processes delivering one message, explored step by step for the two promises the ledger makes: one
  routing at a time, and the message's effect done once (formal/Check.lean runs the explorations).

What commits a message besides its marker (`recorded`) is a record keyed by its id: its job record, or the delivery
record of the supplement the marker names (`committed_by_record`). The marker names the supplement's topic before the
words are sent; before it did (`Config.named := false`), two routings of one message that took different routes, a
supplement into the running turn and then, that turn having ended, a new turn, did the words twice.
-/

namespace CoveyFormal.Inbound

/-- What the classifier reads of the marker. -/
inductive Marker where
  /-- No file. -/
  | absent
  /-- Empty, not JSON, or JSON that is not an object (an older release's bare marker, or a torn write). -/
  | blank
  /-- A JSON object: its `completed`, whether it has a `fate`, and whether `in_flight` is `True`. -/
  | row (completed fate inFlight : Bool)
deriving DecidableEq, Repr, Hashable, Inhabited

/-- What a delivery does after reading the marker. -/
inductive Outcome where
  /-- The file is gone: try `claim_once` again. -/
  | claim
  /-- Write our own in-flight record over it and route the message. -/
  | reclaim
  /-- A live process holds it: raise `ClaimHeldError`, the delivery is retried. -/
  | inFlight
  /-- Routed already (finished, a fate, or a job record): a duplicate, skipped. -/
  | completed
deriving DecidableEq, Repr, Hashable

/-- `_classify_or_reclaim_locked`, one pass. `recorded`: a record outside the marker commits the message
(`committed_by_record`: `jobs/<message id>`, or the delivery record of the supplement the marker names). `alive`: the
in-flight record's process is still the same live process (`_holder_alive`). -/
def classify : Marker → Bool → Bool → Outcome
  | .absent, _, _ => .claim
  | .blank, recorded, _ => if recorded then .completed else .reclaim
  | .row c f i, recorded, alive =>
    if c || f || recorded then .completed
    else if !i then .completed
    else if alive then .inFlight
    else .reclaim

def markers : List Marker :=
  [.absent, .blank] ++ [false, true].flatMap fun c => [false, true].flatMap fun f => [false, true].map fun i => .row c f i

/-! ## Facts about the decision table -/

/-- A message with a record, a fate or a finished routing is never routed again. -/
theorem committed_is_completed (m : Marker) (alive : Bool) (h : m ≠ .absent) :
    classify m true alive = .completed := by
  cases m with
  | absent => exact absurd rfl h
  | blank => rfl
  | row c f i => simp [classify]

theorem done_row_is_completed (c f i recorded alive : Bool) (h : c = true ∨ f = true) :
    classify (.row c f i) recorded alive = .completed := by
  rcases h with h | h <;> simp [classify, h]

/-- A delivery takes over a marker only when nothing was committed and nobody live holds it: a blank marker (which
names no holder), or an in-flight record whose process is gone. -/
theorem reclaim_only_uncommitted (m : Marker) (recorded alive : Bool) (h : classify m recorded alive = .reclaim) :
    recorded = false ∧ (m = .blank ∨ (m = .row false false true ∧ alive = false)) := by
  cases m with
  | absent => simp [classify] at h
  | blank => cases recorded <;> simp_all [classify]
  | row c f i => cases c <;> cases f <;> cases i <;> cases recorded <;> cases alive <;> simp_all [classify]

/-- A live holder is never taken over. -/
theorem live_holder_kept (recorded : Bool) :
    classify (.row false false true) recorded true ≠ .reclaim := by
  cases recorded <;> simp [classify]

/-! ## Processes delivering one message -/

/-- How a route's effect is recorded. `job`: a job record keyed by the message id is written with it (a new turn).
`keyed`: the effect keeps a record of its own keyed by the message id and does nothing the second time (a supplement's
delivery record); its fate is noted later, and the record commits the message only when the marker names it
(`Config.named`). `apart`: the effect has no such record and its fate is noted later. -/
inductive Effect where
  | job
  | keyed
  | apart
deriving DecidableEq, Repr, Hashable

structure Proc where
  alive : Bool := true
  /-- Bumped each time a process starts in this slot: a new start time, maybe the same pid. -/
  epoch : Nat := 0
  routing : Bool := false
  effected : Bool := false
deriving DecidableEq, Repr, Hashable

structure St where
  marker : Marker := .absent
  /-- The slot and epoch the in-flight record names. -/
  holder : Option (Nat × Nat) := none
  hasJob : Bool := false
  /-- The message's effects done so far. -/
  effects : Nat := 0
  /-- A keyed effect's own record exists. -/
  keyedDone : Bool := false
  procs : List Proc := [{}, {}]
deriving DecidableEq, Repr, Hashable

structure Config where
  /-- `/proc` gives a start time, so a reused pid is told apart (Linux); without it (macOS) the pid alone is checked. -/
  procStart : Bool := true
  /-- The ways a route may record its effect. -/
  effects : List Effect := [.job, .keyed, .apart]
  /-- Routing may raise after its effect: `release_if_uncommitted` runs. -/
  raises : Bool := true
  /-- Processes may die and start again. -/
  crashes : Bool := true
  /-- An older release's process claims with a bare marker (`claim_once` without a payload) and routes. -/
  legacy : Bool := false
  /-- The marker names a keyed effect's record before the effect (`supplement_topic`), so that record commits the
  message as a job record does. `false` is the ledger before it did. -/
  named : Bool := true

def St.proc (s : St) (p : Nat) : Proc := s.procs.getD p {}

def St.setProc (s : St) (p : Nat) (f : Proc → Proc) : St :=
  { s with procs := s.procs.modify p f }

def holderAlive (cfg : Config) (s : St) : Bool :=
  match s.holder with
  | none => false
  | some (p, e) => (s.proc p).alive && (!cfg.procStart || (s.proc p).epoch == e)

/-- `committed_by_record`: a job record, or a keyed effect's record the marker names. -/
def St.recorded (cfg : Config) (s : St) : Bool := s.hasJob || (cfg.named && s.keyedDone)

/-- `release_if_uncommitted`: the marker goes unless it says the message was finished or given a fate, or a record
commits it. -/
def release (cfg : Config) (s : St) : St :=
  match s.marker with
  | .row c f _ => if c || f || s.recorded cfg then s else { s with marker := .absent, holder := none }
  | _ => if s.recorded cfg then s else { s with marker := .absent, holder := none }

/-- `release_if_uncommitted` never removes the marker of a message a record commits: the retried delivery finds it and
is a duplicate (with `committed_is_completed`). -/
theorem release_keeps_recorded (cfg : Config) (s : St) (h : s.recorded cfg = true) : release cfg s = s := by
  unfold release
  cases hm : s.marker <;> simp [h]

def steps (cfg : Config) (s : St) : List (String × St) :=
  (List.range s.procs.length).flatMap fun p =>
    let me := s.proc p
    let claimed (t : St) : St :=
      { (t.setProc p fun q => { q with routing := true, effected := false }) with
        marker := .row false false true, holder := some (p, me.epoch) }
    let deliver : List (String × St) :=
      if !me.alive || me.routing then [] else
      match classify s.marker (s.recorded cfg) (holderAlive cfg s) with
      | .claim => [(s!"p{p} delivers: claims", claimed s)]
      | .reclaim => [(s!"p{p} delivers: reclaims", claimed s)]
      | _ => []
    let legacy : List (String × St) :=
      if cfg.legacy && me.alive && !me.routing && s.marker == .absent then
        [(s!"p{p} (older release) claims a bare marker",
          { (s.setProc p fun q => { q with routing := true, effected := false }) with marker := .blank, holder := none })]
      else []
    let effect : List (String × St) :=
      if !(me.alive && me.routing && !me.effected) then [] else
      cfg.effects.map fun e =>
        let t := { (s.setProc p fun q => { q with effected := true }) with effects := s.effects + 1 }
        match e with
        | .job => (s!"p{p} routes: a job record with the effect", { t with hasJob := true })
        | .keyed =>
          if s.keyedDone then (s!"p{p} routes: the keyed effect is there already", s.setProc p fun q => { q with effected := true })
          else (s!"p{p} routes: a keyed effect, fate noted later", { t with keyedDone := true })
        | .apart => (s!"p{p} routes: an effect, fate noted later", t)
    let note : List (String × St) :=
      if !(me.alive && me.routing && me.effected) then [] else
      let marker := match s.marker with
        | .row c _ i => .row c true i
        | _ => .row false true false
      [(s!"p{p} notes the fate", { s with marker := marker })]
    let finish : List (String × St) :=
      if !(me.alive && me.routing) then [] else
      let marker := match s.marker with
        | .row _ f _ => .row true f false
        | m => m
      [(s!"p{p} finishes the claim", { (s.setProc p fun q => { q with routing := false }) with marker := marker })]
    let raise : List (String × St) :=
      if !(cfg.raises && me.alive && me.routing) then [] else
      [(s!"p{p} raises: release_if_uncommitted", release cfg (s.setProc p fun q => { q with routing := false }))]
    let crash : List (String × St) :=
      if !cfg.crashes then [] else
      if me.alive then [(s!"p{p} dies", s.setProc p fun q => { q with alive := false, routing := false })]
      else [(s!"p{p} starts again", s.setProc p fun q => { q with alive := true, epoch := q.epoch + 1 })]
    deliver ++ legacy ++ effect ++ note ++ finish ++ raise ++ crash

/-- At most one live process routes the message. -/
def oneRouting (s : St) : Bool := (s.procs.filter fun p => p.alive && p.routing).length ≤ 1

/-- The message's effect is done at most once. -/
def onceEffect (s : St) : Bool := s.effects ≤ 1

/-- Epochs are bounded so the search ends; three restarts per slot are plenty for these runs. -/
def bounded (s : St) : Bool := s.procs.all fun p => p.epoch ≤ 2

def check (cfg : Config) (inv : St → Bool) (depth : Nat := 12) :=
  explore (fun s => (steps cfg s).filter (fun (_, t) => bounded t)) inv {} depth

end CoveyFormal.Inbound
