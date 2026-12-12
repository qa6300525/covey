/-!
# A job record's status

`covey/core/statuses.py`: a job's `status` moves only along `JOB_TRANSITIONS`, and `merge_job_record` keeps a late
write (a heartbeat after the job ended) from moving it back. Three repairs may leave an ended status and are written
out there: a continuation after an answer or a failed delivery (`recovery`), a saved reply delivered after all
(`delivery_repaired`), a deferred question whose card could not be sent (`deferred_delivery_failed`); and the policy
guard turns any job cancelled (`policy_guard_finalized`).

`mergeStatus` is the status `merge_job_record` leaves, from the flags it reads. Proved: an ended job leaves its status
only by those repairs and the guard, and never goes back to queued or running.
-/

namespace CoveyFormal.JobStatus

inductive JS where
  | waitingWorkspace | queued | running | cancelRequested | waitingUser
  | continued | done | failed | cancelled | interrupted
deriving DecidableEq, Repr, Hashable, Inhabited

def JS.all : List JS :=
  [.waitingWorkspace, .queued, .running, .cancelRequested, .waitingUser, .continued, .done, .failed, .cancelled,
   .interrupted]

/-- The Python name. -/
def JS.name : JS → String
  | .waitingWorkspace => "waiting_workspace" | .queued => "queued" | .running => "running"
  | .cancelRequested => "cancel_requested" | .waitingUser => "waiting_user" | .continued => "continued"
  | .done => "done" | .failed => "failed" | .cancelled => "cancelled" | .interrupted => "interrupted"

/-- `JOB_TRANSITIONS`. -/
def next : JS → List JS
  | .waitingWorkspace => [.queued, .cancelled, .failed]
  | .queued => [.running, .waitingUser, .done, .cancelRequested, .cancelled, .interrupted, .failed]
  | .running => [.done, .failed, .waitingUser, .cancelRequested, .cancelled, .interrupted]
  | .cancelRequested => [.cancelled, .interrupted, .failed, .done]
  | .waitingUser => [.continued, .running, .cancelled, .interrupted]
  | _ => []

def ended (s : JS) : Bool := (next s).isEmpty

def runningish (s : JS) : Bool := s == .queued || s == .running || s == .cancelRequested

/-- What `merge_job_record` reads besides the two statuses. -/
structure Flags where
  /-- The write is a `continued` naming `resumed_by`. -/
  resumedBy : Bool := false
  /-- The current record failed delivering (`delivery_ok` or `question_delivery_ok` False, a checkpoint question error
  or registration pending). -/
  failedDelivery : Bool := false
  /-- The write says `delivery_ok` True. -/
  deliveryOk : Bool := false
  /-- The current record keeps a reply (`final_text`, or an empty one for a deferred question). -/
  savedReply : Bool := false
  /-- The current record's `execution_status` (`done` when it has none). -/
  execution : JS := .done
  /-- The write says `question_delivery_ok` False, and the current record deferred its question while waiting. -/
  deferredFailed : Bool := false
  /-- `policy_guard_finalized` on the current record or the write. -/
  guard : Bool := false
deriving DecidableEq, Repr

/-- The status the merge leaves, and whether it rejected the write's status as illegal. -/
def mergeStatus (old new : JS) (f : Flags) : JS × Bool :=
  let recovery := new == .continued && f.resumedBy && (old == .waitingUser || (old == .failed && f.failedDelivery))
  let repaired := (old == .failed || old == .interrupted) && f.deliveryOk && f.savedReply && new == f.execution
      && !runningish new
  let deferred := (old == .running || old == .waitingUser) && new == .failed && f.deferredFailed
      && f.execution == .waitingUser
  let illegal := new != old && !(next old).contains new && !(recovery || repaired || deferred) && !f.guard
  let status := if illegal then old else new
  (if f.guard then .cancelled else status, illegal)

/-- The policy guard leaves every job cancelled. -/
theorem guard_cancels (old new : JS) (f : Flags) (hg : f.guard = true) : (mergeStatus old new f).1 = .cancelled := by
  simp [mergeStatus, hg]

/-- Without the guard, an ended job's status changes only by a continuation after a failed delivery or by a delivery
repair to the record's own `execution_status`. -/
theorem ended_stays (old new : JS) (f : Flags) (h : ended old = true) (hg : f.guard = false)
    (hx : (mergeStatus old new f).1 ≠ old) :
    (old = .failed ∧ new = .continued ∧ f.resumedBy = true ∧ f.failedDelivery = true) ∨
    ((old = .failed ∨ old = .interrupted) ∧ new = f.execution ∧ f.deliveryOk = true ∧ f.savedReply = true) := by
  cases old <;> simp [ended, next] at h <;> cases new <;>
    simp [mergeStatus, hg, next] at hx ⊢ <;>
    (try (cases hr : f.resumedBy <;> cases hd : f.failedDelivery <;> cases hok : f.deliveryOk <;>
          cases hs : f.savedReply <;> simp_all)) <;>
    (try (cases hx2 : f.execution <;> simp_all))

/-- An ended job never goes back to queued or running. -/
theorem ended_not_back_to_running (old new : JS) (f : Flags) (h : ended old = true) :
    runningish (mergeStatus old new f).1 = false := by
  cases hg : f.guard
  · cases old <;> simp [ended, next] at h <;> cases new <;> simp [mergeStatus, hg, next, runningish] <;>
      (try (cases hx : f.execution <;> simp_all)) <;>
      (repeat (split <;> simp_all))
  · simp [guard_cancels old new f hg, runningish]

/-- The repair is to how the turn ended: without its `!runningish new`, an interrupted job whose `execution_status`
said running would go back to running (merge_job_record checks `not in RUNNING` for this). -/
example : runningish (mergeStatus .interrupted .running
    { deliveryOk := true, savedReply := true, execution := .running }).1 = false := by decide

end CoveyFormal.JobStatus
