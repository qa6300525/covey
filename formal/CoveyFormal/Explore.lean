import Std.Data.HashSet

/-!
Breadth-first search over a small transition system: every state reachable within a bound of steps, and the shortest
path to the first one that breaks an invariant. The models in this library describe their steps as labelled successor
lists; this is the model checker they share.
-/

namespace CoveyFormal

/-- The shortest run of labelled steps from `init` to a state where `ok` is false, within `depth` steps, if there is one.
The second result is how many distinct states were seen, so a clean result says how much it covered. -/
partial def explore {σ : Type} [BEq σ] [Hashable σ]
    (step : σ → List (String × σ)) (ok : σ → Bool) (init : σ) (depth : Nat) :
    Option (List String × σ) × Nat :=
  let rec go (frontier : List (σ × List String)) (seen : Std.HashSet σ) (left : Nat) :
      Option (List String × σ) × Nat :=
    match frontier.find? (fun (s, _) => !ok s) with
    | some (s, path) => (some (path.reverse, s), seen.size)
    | none =>
      if left == 0 then (none, seen.size) else
      let (next, seen) := frontier.foldl (init := ([], seen)) fun (acc, seen) (s, path) =>
        (step s).foldl (init := (acc, seen)) fun (acc, seen) (label, t) =>
          if seen.contains t then (acc, seen) else ((t, label :: path) :: acc, seen.insert t)
      if next.isEmpty then (none, seen.size) else go next.reverse seen (left - 1)
  go [(init, [])] (Std.HashSet.emptyWithCapacity.insert init) depth

end CoveyFormal
