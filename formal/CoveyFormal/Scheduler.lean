import CoveyFormal.Explore

/-!
# Which queued job starts

`covey/core/scheduler.py`: the Bridge's jobs wait in `WorkspaceScheduler.pending` in arrival order and run on at most
`max_workers` slots, `RESERVED` of them for the butler's and the leads' turns. `memoryEligible` is the scheduler's
`memory_eligible` (what may start as far as the queue in memory says) and `dispatch` its dispatch pass (the loop
`run` makes under its lock, `dispatch_pass` in Python), the same rules in the same order.

Proved here for every queue: a pass never starts a second job of a topic that runs, never goes over the slots, and
never lets an ordinary topic take a reserved slot; an ordinary job starts only when no earlier job of its topic waits
and no answer to its topic's question waits behind it. `explore` runs the queue with arrivals, answers, holds, finishes
and deferrals for the rest.
-/

namespace CoveyFormal.Scheduler

inductive Kind where
  /-- An ordinary follow-up: the owner's message, a supplement queued as a turn, a wake-up. -/
  | plain
  /-- A turn that continues after an answered question card (`is_answer_continuation`). -/
  | answer
  /-- A task runner from before a restart, adopted (`detached_run_dir`): it runs already in its own process. -/
  | adopted
deriving DecidableEq, Repr, Hashable, Inhabited

structure Job where
  id : Nat
  topic : Nat
  kind : Kind := .plain
  /-- `start_held_until` is still ahead: held for the owner's next words. -/
  held : Bool := false
  /-- The butler's or a lead's turn (`keeps_slot`): it may take a reserved slot. -/
  keeps : Bool := false
deriving DecidableEq, Repr, Hashable, Inhabited

def sameTopic (job j : Job) : Bool := j.topic == job.topic

/-- `memory_eligible`: whether `pending[i]` may start as far as memory says, and whether its topic's questions must
be read first (only an ordinary job's, and only when there is a state directory to read them in). -/
def memoryEligible (pending : List Job) (i : Nat) (activeTopics : List Nat) (stateDir : Bool) : Bool × Bool :=
  match pending[i]? with
  | none => (false, false)
  | some job =>
    if activeTopics.contains job.topic then (false, false)
    else if job.kind == .adopted then
      (!(pending.take i).any (fun j => sameTopic job j && j.kind == .adopted), false)
    else if pending.any (fun j => sameTopic job j && j.kind == .adopted) then (false, false)
    else if job.held then (false, false)
    else if job.kind == .answer then
      (!(pending.take i).any (fun j => sameTopic job j && j.kind == .answer), false)
    else if (pending.take i).any (sameTopic job) then (false, false)
    else if (pending.drop (i + 1)).any (fun j => sameTopic job j && j.kind == .answer) then (false, false)
    else (true, stateDir)

def topicLimit (limit : Nat) : Nat := max 1 (limit - 2)

def ordinaryCount (active : List Job) : Nat := (active.filter fun j => !j.keeps).length

/-- `room`: a slot is free, and an ordinary topic's job leaves the reserved ones alone. -/
def room (active : List Job) (maxW : Nat) (job : Job) : Bool :=
  active.length < maxW && (ordinaryCount active < topicLimit maxW || job.keeps)

structure Pass where
  pending : List Job
  active : List Job
  /-- A job was ready but its topic's questions were not read this pass: the scheduler scans again at once. -/
  unchecked : Bool
deriving Repr

/-- One dispatch pass. `checked`: the topics whose questions were read before the pass; `blocked`: those of them
found waiting on a question. `fuel` bounds the loop; each turn of it moves `i` on or takes a job out, so
`pending.length + 1` is enough. -/
def dispatchLoop (maxW : Nat) (stateDir : Bool) (checked blocked : List Nat) :
    Nat → List Job → List Job → Nat → Bool → Pass
  | 0, pending, active, _, unchecked => ⟨pending, active, unchecked⟩
  | fuel + 1, pending, active, i, unchecked =>
    match pending[i]? with
    | none => ⟨pending, active, unchecked⟩
    | some job =>
      if active.length < maxW then
        let e := memoryEligible pending i (active.map (·.topic)) stateDir
        if !e.1 || !room active maxW job then dispatchLoop maxW stateDir checked blocked fuel pending active (i + 1) unchecked
        else if e.2 && !checked.contains job.topic then
          dispatchLoop maxW stateDir checked blocked fuel pending active (i + 1) true
        else if e.2 && blocked.contains job.topic then
          dispatchLoop maxW stateDir checked blocked fuel pending active (i + 1) unchecked
        else dispatchLoop maxW stateDir checked blocked fuel (pending.eraseIdx i) (active ++ [job]) i unchecked
      else ⟨pending, active, unchecked⟩

def dispatch (maxW : Nat) (stateDir : Bool) (checked blocked : List Nat) (pending active : List Job) : Pass :=
  dispatchLoop maxW stateDir checked blocked (pending.length + 1) pending active 0 false

/-! ## What a pass keeps -/

theorem eligible_topic_not_active (pending : List Job) (i : Nat) (topics : List Nat) (sd : Bool) (job : Job)
    (hj : pending[i]? = some job) (h : (memoryEligible pending i topics sd).1 = true) :
    topics.contains job.topic = false := by
  unfold memoryEligible at h
  rw [hj] at h
  by_cases hc : job.topic ∈ topics
  · simp [hc] at h
  · simpa using hc

/-- An ordinary job that may start has no earlier job of its topic waiting and no answer of its topic waiting after it. -/
theorem eligible_plain_in_order (pending : List Job) (i : Nat) (topics : List Nat) (sd : Bool) (job : Job)
    (hj : pending[i]? = some job) (hk : job.kind = .plain) (h : (memoryEligible pending i topics sd).1 = true) :
    (pending.take i).any (sameTopic job) = false ∧
    (pending.drop (i + 1)).any (fun j => sameTopic job j && j.kind == .answer) = false := by
  unfold memoryEligible at h
  rw [hj] at h
  simp only [hk] at h
  by_cases h1 : topics.contains job.topic = true <;> simp_all
  by_cases h2 : pending.any (fun j => sameTopic job j && j.kind == .adopted) = true <;> simp_all
  by_cases h3 : job.held = true <;> simp_all
  by_cases h4 : (pending.take i).any (sameTopic job) = true <;> simp_all
  by_cases h5 : (pending.drop (i + 1)).any (fun j => sameTopic job j && j.kind == .answer) = true <;> simp_all

theorem room_slot (active : List Job) (maxW : Nat) (job : Job) (h : room active maxW job = true) :
    active.length < maxW := by
  simp [room] at h
  exact h.1

theorem room_ordinary (active : List Job) (maxW : Nat) (job : Job) (h : room active maxW job = true)
    (hk : job.keeps = false) : ordinaryCount active < topicLimit maxW := by
  simp [room, hk] at h
  exact h.2

/-- The topics of `active` are each there once. -/
def distinctTopics (active : List Job) : Prop := (active.map (·.topic)).Nodup

theorem distinct_append (active : List Job) (job : Job) (hd : distinctTopics active)
    (hn : (active.map (·.topic)).contains job.topic = false) : distinctTopics (active ++ [job]) := by
  have hnot : job.topic ∉ active.map (·.topic) := by simpa using hn
  unfold distinctTopics at *
  rw [List.map_append, List.nodup_append]
  refine ⟨hd, by simp, ?_⟩
  intro a ha b hb hab
  simp at hb
  subst hb
  subst hab
  exact hnot ha

/-- A pass keeps every running topic to one job, never goes over the slots, and never lets ordinary topics take the
reserved slots. -/
theorem dispatchLoop_safe (maxW : Nat) (sd : Bool) (checked blocked : List Nat) :
    ∀ (fuel : Nat) (pending active : List Job) (i : Nat) (u : Bool),
      distinctTopics active → active.length ≤ maxW → ordinaryCount active ≤ topicLimit maxW →
      let r := dispatchLoop maxW sd checked blocked fuel pending active i u
      distinctTopics r.active ∧ r.active.length ≤ maxW ∧ ordinaryCount r.active ≤ topicLimit maxW := by
  intro fuel
  induction fuel with
  | zero => intro pending active i u hd hl ho; exact ⟨hd, hl, ho⟩
  | succ fuel ih =>
    intro pending active i u hd hl ho
    simp only [dispatchLoop]
    split
    · exact ⟨hd, hl, ho⟩
    · rename_i job hj
      split
      · split
        · exact ih _ _ _ _ hd hl ho
        · rename_i hok
          have he : (memoryEligible pending i (active.map (·.topic)) sd).1 = true := by
            cases h : (memoryEligible pending i (active.map (·.topic)) sd).1 <;> simp_all
          have hr : room active maxW job = true := by
            cases h : room active maxW job <;> simp_all
          split
          · exact ih _ _ _ _ hd hl ho
          · split
            · exact ih _ _ _ _ hd hl ho
            · apply ih
              · exact distinct_append active job hd (eligible_topic_not_active pending i _ sd job hj he)
              · have := room_slot active maxW job hr
                simp; omega
              · cases hk : job.keeps
                · have := room_ordinary active maxW job hr hk
                  simp [ordinaryCount, List.filter_append, hk] at this ⊢
                  omega
                · simp [ordinaryCount, List.filter_append, hk] at ho ⊢
                  exact ho
      · exact ⟨hd, hl, ho⟩


/-! ## The queue over time

`run` makes a pass in two halves: under its lock it notes which topics' questions to read (`scan`), reads them
without the lock, then dispatches under the lock again with what it read (`dispatch`); jobs may arrive and finish in
between. A dispatched ordinary job is checked once more before it starts (`job_dispatch.py`, under the topic's lock):
a topic that waits by then puts it back (`DEFERRED`, `_requeue_deferred`). -/

structure Running where
  job : Job
  /-- Past the recheck in `job_dispatch.py`: its backend starts. -/
  started : Bool := false
deriving DecidableEq, Repr, Hashable

structure QState where
  pending : List Job := []
  active : List Running := []
  /-- Topics waiting on an open question or a `waiting_user` turn (`topic_waiting_for_question`). -/
  waiting : List Nat := []
  /-- Jobs still to arrive, in order. -/
  arrivals : List Job := []
  /-- What the first half of a pass read: the topics it checked and those of them that wait. -/
  snapshot : Option (List Nat × List Nat) := none
  /-- Questions that may still turn up from outside the topic's turns (a lead releasing a held one). -/
  outsideAsks : Nat := 0
  nextId : Nat := 50
  /-- What a dispatch did against the rules, if anything. -/
  broke : Option String := none
deriving DecidableEq, Repr, Hashable

def maxW : Nat := 3

def requeueDeferred (pending : List Job) (job : Job) : List Job :=
  let pos := (pending.findIdx? (sameTopic job)).getD 0
  pending.insertIdx pos job

/-- What a pass started against the queue's rules: an ordinary job ahead of an earlier job of its topic, ahead of an
answer to its topic, or while its topic was read as waiting. -/
def judge (before : List Job) (blocked : List Nat) (started : List Job) (after : List Job) : Option String :=
  started.findSome? fun job =>
    if job.kind != .plain then none
    else if after.any (fun j => sameTopic job j && j.kind == .plain && j.id < job.id) then
      some s!"job {job.id} started ahead of an earlier job of topic {job.topic}"
    else if after.any (fun j => sameTopic job j && j.kind == .answer) then
      some s!"job {job.id} started ahead of an answer of topic {job.topic}"
    else if blocked.contains job.topic then some s!"job {job.id} started while topic {job.topic} was read as waiting"
    else if before.isEmpty then none else none

def qsteps (s : QState) : List (String × QState) :=
  let arrive := match s.arrivals with
    | [] => []
    | job :: rest =>
      let t := { s with pending := s.pending ++ [job], arrivals := rest }
      [(s!"job {job.id} (topic {job.topic}, {repr job.kind}) arrives", t)]
  let activeJobs := s.active.map (·.job)
  let scan := if s.snapshot.isSome || s.pending.isEmpty then [] else
    let checked := ((List.range s.pending.length).filterMap fun i =>
      let e := memoryEligible s.pending i (activeJobs.map (·.topic)) true
      match s.pending[i]? with
      | some job => if e.1 && e.2 && room activeJobs maxW job then some job.topic else none
      | none => none).eraseDups
    [("scan reads the questions", { s with snapshot := some (checked, checked.filter s.waiting.contains) })]
  let dispatchStep := match s.snapshot with
    | none => []
    | some (checked, blocked) =>
      let r := dispatch maxW true checked blocked s.pending activeJobs
      let started := r.active.drop activeJobs.length
      let running : List Running := started.map fun j => { job := j }
      let broke := s.broke <|> judge s.pending blocked started r.pending
      [("dispatch", { s with pending := r.pending, active := s.active ++ running, snapshot := none, broke := broke })]
  let perJob := s.active.flatMap fun run =>
    let rest := s.active.erase run
    let recheck :=
      if run.started then []
      else if run.job.kind == .plain && s.waiting.contains run.job.topic then
        let t := { s with active := rest, pending := requeueDeferred s.pending run.job }
        [(s!"job {run.job.id} deferred: topic waits", t)]
      else [(s!"job {run.job.id} passes the recheck", { s with active := rest ++ [{ run with started := true }] })]
    let finish := if !run.started then [] else
      let asked := { s with active := rest, waiting := s.waiting ++ [run.job.topic] }
      [(s!"job {run.job.id} ends", { s with active := rest }), (s!"job {run.job.id} ends asking a question", asked)]
    recheck ++ finish
  let answer := s.waiting.eraseDups.map fun t =>
    let job : Job := { id := s.nextId, topic := t, kind := .answer }
    let u := { s with waiting := s.waiting.filter (· != t), pending := s.pending ++ [job], nextId := s.nextId + 1 }
    (s!"topic {t}'s question answered: job {job.id} continues it", u)
  let unhold := (s.pending.filter (·.held)).map fun job =>
    (s!"job {job.id}'s hold ends", { s with pending := s.pending.map fun j => if j == job then { j with held := false } else j })
  let ask := if s.outsideAsks == 0 then [] else
    (s.active.filter (·.started)).map fun run =>
      let t := { s with waiting := s.waiting ++ [run.job.topic], outsideAsks := s.outsideAsks - 1 }
      (s!"a question for topic {run.job.topic} turns up from outside", t)
  arrive ++ scan ++ dispatchStep ++ perJob ++ answer ++ unhold ++ ask

/-- A started ordinary job runs while its topic waits on a question. -/
def runsWhileWaiting (s : QState) : Bool :=
  s.active.any fun run => run.started && run.job.kind == .plain && s.waiting.contains run.job.topic

def queueOk (s : QState) : Bool :=
  s.broke.isNone && ((s.active.map (·.job.topic)).eraseDups.length == s.active.length)

/-- Nothing runs, nothing waits on the owner, nothing is held, and yet a full pass would start nothing. -/
def stalls (s : QState) : Bool :=
  !s.pending.isEmpty && s.active.isEmpty && s.waiting.isEmpty && s.snapshot.isNone && s.arrivals.isEmpty
    && !s.pending.any (·.held)
    && (let checked := s.pending.map (·.topic)
        (dispatch maxW true checked [] s.pending []).active.isEmpty)

def bounded (s : QState) : Bool := s.waiting.length ≤ 2 && s.nextId ≤ 53

def qcheck (init : QState) (inv : QState → Bool) (depth : Nat := 16) :=
  explore (fun s => (qsteps s).filter (fun (_, t) => bounded t)) inv init depth

/-- Two topics: topic 0 gets two follow-ups, topic 1 a held one and an ordinary one, and a runner adopted after a
restart for topic 1, all while turns end and ask questions. -/
def mixed : QState :=
  { arrivals := [{ id := 1, topic := 0 }, { id := 2, topic := 1, held := true }, { id := 3, topic := 0 },
                 { id := 4, topic := 1, kind := .adopted }, { id := 5, topic := 1 }, { id := 6, topic := 2, keeps := true }] }

end CoveyFormal.Scheduler
