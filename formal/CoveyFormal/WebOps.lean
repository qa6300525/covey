import CoveyFormal.Explore

/-!
# The web page's optimistic operations

`web/client/src/data/opCore.ts`: an operation the page sends (a rename, a stop, a message, marking a result seen…) is
drawn as done before Covey answers, and its phase on the page says how far it got. Receipts reach the page from several
places at once, in any order and sometimes twice: the POST's own reply, the receipt the page polls for, the outbox rows
that come with a topic's turns and the hall's room, a recheck after a reload. `nextPhase` (`step` below) is the one rule
they all go through.

Proved here, for every phase and every list of events:
* Covey's verdict (done, or rejected) is final: no later, repeated or reordered event changes it, so a rejected
  operation is never drawn again, and a done one is never drawn as unsent (which would invite sending it twice);
* the first verdict decides, so a server that gives one verdict gets the same phase on the page whatever the order and
  the duplicates of the events around it;
* the same event twice is the same as once;
* reconciling against fresh data (`retainOp`) keeps an operation not yet confirmed for 24 hours unless the data already
  shows it, keeps a done one at most a minute, never drops a failed bubble the owner has not dealt with, and whatever it
  keeps is still drawn (`overlayFresh`);
* a mark-as-seen intent (`web/client/src/data/topicSeen.ts`, `seenCovers`) never hides a newer result.

`stepBefore` is how the callers changed the phase before they all went through `nextPhase`: each wrote its own phase.
formal/Check.lean explores both from a new operation; the old one loses a verdict in two steps (the shortest: the outbox
row said done, then the POST's late reply set it back to waiting; as short, a rejection read from the outbox, then the
receipt's wait running out turned it back into "waiting for Covey" and drew it again).
-/

namespace CoveyFormal.WebOps

inductive Phase where
  | sending | waiting | awaitingConfirm | done | failed | unsent
deriving DecidableEq, Repr, Hashable, Inhabited

def Phase.all : List Phase := [.sending, .waiting, .awaitingConfirm, .done, .failed, .unsent]

/-- The TypeScript name. -/
def Phase.name : Phase → String
  | .sending => "sending" | .waiting => "waiting" | .awaitingConfirm => "awaiting_confirm"
  | .done => "done" | .failed => "failed" | .unsent => "unsent"

inductive Event where
  /-- The web service took it (the POST returned), Covey has not done it yet. -/
  | posted
  /-- It never reached the web service: the POST failed, or after a reload the receipt says there is no such operation. -/
  | lost
  /-- A recheck says it is still waiting in the outbox. -/
  | queued
  /-- No answer within the wait, the page went away, or a recheck could not reach the service. -/
  | timeout
  /-- Covey did it (a receipt or an outbox row). -/
  | done
  /-- Covey rejected it. -/
  | failed
deriving DecidableEq, Repr, Hashable, Inhabited

def Event.all : List Event := [.posted, .lost, .queued, .timeout, .done, .failed]

def Event.name : Event → String
  | .posted => "posted" | .lost => "lost" | .queued => "queued" | .timeout => "timeout"
  | .done => "done" | .failed => "failed"

/-- Covey's verdict, the phases nothing changes any more. -/
def verdict : Phase → Bool
  | .done | .failed => true
  | _ => false

/-- The phase a verdict event leaves. -/
def Event.verdict? : Event → Option Phase
  | .done => some .done
  | .failed => some .failed
  | _ => none

/-- `nextPhase`. -/
def step : Phase → Event → Phase
  | .done, _ => .done
  | .failed, _ => .failed
  | _, .done => .done
  | _, .failed => .failed
  | _, .queued => .waiting
  | .sending, .posted => .waiting
  | p, .posted => p
  | _, .lost => .unsent
  | .sending, .timeout => .awaitingConfirm
  | .waiting, .timeout => .awaitingConfirm
  | p, .timeout => p

def run : Phase → List Event → Phase
  | p, [] => p
  | p, e :: es => run (step p e) es

/-- `isOverlayPhase`: drawn as if done. -/
def overlay : Phase → Bool
  | .sending | .waiting | .awaitingConfirm | .done => true
  | _ => false

def unconfirmed : Phase → Bool
  | .sending | .waiting | .awaitingConfirm => true
  | _ => false

/-- How far it got: sent, then heard of (or lost), then decided. -/
def tier : Phase → Nat
  | .sending => 0
  | .waiting | .awaitingConfirm | .unsent => 1
  | .done | .failed => 2

theorem step_verdict (p : Phase) (e : Event) (h : verdict p = true) : step p e = p := by
  cases p <;> cases e <;> simp_all [verdict, step]

theorem step_idem (p : Phase) (e : Event) : step (step p e) e = step p e := by
  cases p <;> cases e <;> rfl

theorem tier_mono (p : Phase) (e : Event) : tier p ≤ tier (step p e) := by
  cases p <;> cases e <;> decide

theorem run_verdict (p : Phase) (es : List Event) (h : verdict p = true) : run p es = p := by
  induction es generalizing p with
  | nil => rfl
  | cons e es ih => simp only [run, step_verdict p e h]; exact ih p h

/-- A rejected operation is never drawn again, whatever comes after. -/
theorem failed_not_drawn (es : List Event) : overlay (run .failed es) = false := by
  rw [run_verdict .failed es rfl]; rfl

/-- Not reaching the service is never believed over Covey's own word that it did it. -/
theorem done_never_unsent (es : List Event) : run .done es = .done := run_verdict .done es rfl

theorem step_keeps_open (p : Phase) (e : Event) (hp : verdict p = false) (he : e.verdict? = none) :
    verdict (step p e) = false := by
  cases p <;> cases e <;> simp_all [verdict, step, Event.verdict?]

theorem step_takes_verdict (p : Phase) (e : Event) (w : Phase) (hp : verdict p = false) (he : e.verdict? = some w) :
    step p e = w := by
  cases p <;> cases e <;> simp_all [verdict, step, Event.verdict?]

theorem verdict_of_event (e : Event) (w : Phase) (he : e.verdict? = some w) : verdict w = true := by
  cases e <;> simp_all [Event.verdict?] <;> subst he <;> rfl

def firstVerdict : List Event → Option Phase
  | [] => none
  | e :: es => match e.verdict? with
    | some w => some w
    | none => firstVerdict es

/-- The first verdict among the events decides the phase. -/
theorem run_first_verdict (p : Phase) (es : List Event) (w : Phase) (hp : verdict p = false)
    (h : firstVerdict es = some w) : run p es = w := by
  induction es generalizing p with
  | nil => simp [firstVerdict] at h
  | cons e es ih =>
    simp only [run]
    cases he : e.verdict? with
    | none =>
      simp only [firstVerdict, he] at h
      exact ih (step p e) (step_keeps_open p e hp he) h
    | some w' =>
      simp only [firstVerdict, he, Option.some.injEq] at h
      subst h
      rw [step_takes_verdict p e w' hp he]
      exact run_verdict w' es (verdict_of_event e w' he)

theorem first_verdict_of_consistent (es : List Event) (w : Phase)
    (hsome : ∃ e ∈ es, e.verdict? = some w) (hcons : ∀ e ∈ es, ∀ w', e.verdict? = some w' → w' = w) :
    firstVerdict es = some w := by
  induction es with
  | nil => simp at hsome
  | cons e es ih =>
    cases he : e.verdict? with
    | some w' => simp only [firstVerdict, he, hcons e (by simp) w' he]
    | none =>
      simp only [firstVerdict, he]
      obtain ⟨x, hx, hxw⟩ := hsome
      have hx' : x ∈ es := by
        cases List.mem_cons.mp hx with
        | inl h => subst h; simp [he] at hxw
        | inr h => exact h
      exact ih ⟨x, hx', hxw⟩ (fun y hy w'' hyw => hcons y (List.mem_cons_of_mem e hy) w'' hyw)

/-- Receipts out of order and twice over: when the server gives one verdict, the page ends on it, whatever the order of
the events, how often each comes, and the phases it went through before. -/
theorem order_free (p : Phase) (es : List Event) (w : Phase) (hp : verdict p = false)
    (hsome : ∃ e ∈ es, e.verdict? = some w) (hcons : ∀ e ∈ es, ∀ w', e.verdict? = some w' → w' = w) :
    run p es = w :=
  run_first_verdict p es w hp (first_verdict_of_consistent es w hsome hcons)

/-! ## Reconciling against fresh data -/

/-- `PENDING_OP_TTL_MS`, `DONE_HOLD_MS`, and `ANSWER_RUNNING_HOLD_MS`. -/
def ttl : Nat := 86400000
def hold : Nat := 60000
def longHold : Nat := 600000

/-- Done retention limit: 1 minute normally, or 10 minutes for a confirmed answer bubble while its topic keeps running. -/
def doneHold (extended : Bool) : Nat :=
  if extended then longHold else hold

/-- `retainOp`, with the times as ages: `age` since the operation was made, `doneAge` since Covey said done. -/
def retain (p : Phase) (age doneAge : Nat) (converged : Bool) (extended : Bool := false) : Bool :=
  if p == .failed || p == .unsent then true
  else if age ≥ ttl then false
  else if p == .done && doneAge ≥ doneHold extended then false
  else !converged

/-- `overlayFresh`. -/
def fresh (p : Phase) (age doneAge : Nat) (extended : Bool := false) : Bool :=
  overlay p && (if p == .done then decide (doneAge < doneHold extended) else decide (age < ttl))

/-- Not confirmed yet, younger than a day, and the data does not show it yet: kept, so the page does not flick back. -/
theorem keeps_unconfirmed (p : Phase) (age doneAge : Nat) (extended : Bool) (hp : unconfirmed p = true) (ha : age < ttl) :
    retain p age doneAge false extended = true := by
  cases p <;> simp_all [unconfirmed, retain] <;> omega

/-- A done operation is kept at most `doneHold extended` after Covey said so (1 minute normally, 10 minutes for a running answer bubble). -/
theorem done_held_briefly (age doneAge : Nat) (c extended : Bool) (h : retain .done age doneAge c extended = true) :
    doneAge < doneHold extended := by
  revert h
  simp only [retain]
  by_cases ha : age ≥ ttl <;> by_cases hd : doneAge ≥ doneHold extended <;> simp [ha, hd] <;> omega

/-- A failed bubble waits for the owner: reconciling never drops it. -/
theorem failed_kept (age doneAge : Nat) (c extended : Bool) :
    retain .failed age doneAge c extended = true ∧ retain .unsent age doneAge c extended = true := by
  simp [retain]

/-- What reconciling keeps of what is drawn, is still drawn. -/
theorem kept_is_drawn (p : Phase) (age doneAge : Nat) (c extended : Bool) (ho : overlay p = true)
    (h : retain p age doneAge c extended = true) : fresh p age doneAge extended = true := by
  cases p <;> simp_all [overlay, retain, fresh] <;> omega

/-! ## Mark as seen (topicSeen.ts) -/

/-- A topic's result as the page shows it: its round, its latest job id (or key), when it was updated. -/
structure Shown where
  round : Nat
  latest : String
  updated : Nat
deriving DecidableEq, Repr

/-- `seenCovers`: whether a seen intent made for one result still covers the result shown now. -/
def covers (t i : Shown) : Bool :=
  if t.round > i.round then false
  else if i.latest != "" && t.latest != "" then t.latest == i.latest
  else decide (t.updated ≤ i.updated)

/-- A newer round is never hidden by an older seen intent. -/
theorem newer_round_shows (t i : Shown) (h : t.round > i.round) : covers t i = false := by
  simp [covers, h]

/-- A different latest job is never hidden either. -/
theorem other_job_shows (t i : Shown) (h1 : i.latest ≠ "") (h2 : t.latest ≠ "") (h3 : t.latest ≠ i.latest) :
    covers t i = false := by
  simp [covers, h1, h2, h3]

/-- The intent made from a result covers that result. -/
theorem covers_self (t : Shown) : covers t t = true := by
  simp [covers]

/-! ## Exploration: one operation, a consistent server, any order of events -/

/-- The phases the callers wrote themselves before `nextPhase`: the receipt's timeout wrote waiting for Covey, the POST's
reply waiting, its error unsent, whatever the phase was by then. -/
def stepBefore : Phase → Event → Phase
  | _, .posted => .waiting
  | _, .lost => .unsent
  | _, .queued => .waiting
  | _, .timeout => .awaitingConfirm
  | _, .done => .done
  | _, .failed => .failed

/-- The page's phase and the verdict the server gave so far. -/
structure St where
  phase : Phase := .sending
  said : Option Phase := none
deriving DecidableEq, Repr, Hashable

/-- Every event, but the server never gives two different verdicts. -/
def moves (rule : Phase → Event → Phase) (s : St) : List (String × St) :=
  Event.all.filterMap fun e =>
    match e.verdict?, s.said with
    | some w, some v => if w == v then some (e.name, { s with phase := rule s.phase e }) else none
    | some w, none => some (e.name, { phase := rule s.phase e, said := some w })
    | none, _ => some (e.name, { s with phase := rule s.phase e })

/-- Once the server said, the page shows what it said. -/
def keepsVerdict (s : St) : Bool :=
  match s.said with
  | some v => s.phase == v
  | none => true

def check (rule : Phase → Event → Phase) : Option (List String × St) × Nat :=
  explore (moves rule) keepsVerdict {} 6

end CoveyFormal.WebOps
