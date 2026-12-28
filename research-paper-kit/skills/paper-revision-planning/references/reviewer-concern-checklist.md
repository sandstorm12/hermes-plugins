# Reviewer concern → the minimum experiment

Per axis: what to vary, what to measure, what counts as an answer — and the honest one-line
scope-out when it is not run. Sort the reviews by axis first; new environments of the same
kind answer only "task breadth".

## 1. Goal coverage ("one fixed goal per environment")

- Vary: K goal configurations per env instead of a constant (`TARGET_GOAL` / `GOAL_CELL`);
  goal distance and horizon; train on some, evaluate held-out goals.
- Measure: success on the training goals and the held-out goals, distance-normalised success,
  sample efficiency, >=5 seeds.
- Answer: held-out goals work beyond the direct pixel GCSL / PPO baselines.
- Else: drop "goal space" / "navigable" and call the method single-goal visual reaching.

## 2. Task breadth

- Vary the axes the claim generalises over: action dimension (1 → 20), discrete vs continuous,
  dynamics vs quasi-static reach, navigation with walls vs partial view.
- Say whether any hyperparameter differs per env (no silent per-env tuning); a held-out family
  never tuned is the strongest version; every env must close and a failure is a reported row.

## 3. Visual conditions and the motion mask

- Optional stress tests, one factor at a time on a representative subset: distractors, camera
  motion, lighting, held-out appearances; measure seen/unseen degradation. If not run, state
  the limit in the claim text: static cameras, fixed visuals.
- A motion-mask proxy (thresholded frame difference) is validated against simulator masks used
  for evaluation only: task-object precision/recall or IoU, fraction of mask mass on background,
  threshold sensitivity, correlation with downstream success. Else replace the proxy or drop
  the "task-relevant motion" claim.

## 4. Privileged simulator state

- Compare: oracle pipeline (diagnostic only), uniform data coverage / sampling, and a genuinely
  state-free replacement (interaction visitation, pixels, learned embedding); match interactions
  and compute; measure success and pretraining-data coverage.
- Answer: state-free recovers most of the oracle gain. Else the claim is "state-assisted
  representation pretraining" and the text names what state is used for.

## 5. Attribution (several changes at once)

- Preregistered subset (the hardest env + one solved env): no pretraining; plain autoencoder;
  +motion weighting; +VICReg; +EigenReg; leave-one-out of the full model; frozen vs jointly
  fine-tuned; identical training data; loss weights and schedules varied separately, one at a
  time under a predeclared schedule.
- Answer: reproducible deltas show which components matter; if only the full package helps,
  claim a package effect, not independent benefits.

## 6. The mechanism claim (e.g. linear decodability)

- Probes on disjoint trajectory splits, continuous coordinates and angle-appropriate targets;
  linear + tuned MLP probes; neighbourhood preservation (kNN agreement, trustworthiness,
  latent-vs-state distance correlation); a policy-capacity control (deeper/wider actor, matched
  tuning) for any negative control; never rest the claim on one constructed representation.
- Causal wording needs an intervention on the representation/goal interface (linear-readout
  bottleneck vs raw latent; linear metric vs neighbourhood-preserving relabelling) and the
  measured success change. Without it: "is associated with".

## 7. Baselines

- Shared benchmark with the named prior methods, official code where it exists; reproduce a
  published result first; match observations, goal specification, data/interaction budgets and
  tuning; report success and sample efficiency. Porting the method to their benchmark beats
  comparing reimplementations only in our suite; a clearly reported trade-off is an answer.

## 8. Reporting

- >=5 seeds; per-seed success, aggregate mean, seed-level confidence intervals, raw integer
  successes/episodes; exact train/val/test goal splits, state usage, data collection, sampling
  weights, pretraining schedules, tuning and evaluation timing; include every env and failure.
- Any mean that does not lie on the 1/(seeds x episodes) grid (e.g. 3 seeds x 100 episodes
  gives a 1/300 grid) is recomputed from the raw logs; retitle/abstract to the evidence obtained.

## Order the work

1. The claim-driven items (1, 4, 5, 6-for-representation-claims, 8) are the minimum decisive
   set. 2, 3 and the causal intervention are conditional; 3's stress tests are optional.
2. Item that fixes the loudest objection goes first; the item that can cancel others next.
3. Anything scoped out is named in one sentence in the paper's limitations — not left for a
   reviewer to notice.
