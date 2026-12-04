# ADR-002: Avoiding Conflicts with Self-Healing GitOps Controllers

- **Status:** Accepted
- **Context:** Kolapata Pay's `infra/mesh` repository is continuously synced by an Argo CD / Flux GitOps controller with `self_heal_enabled=true`. Applying an out-of-band cluster patch causes a 30-second flapping loop (`0.7% ↔ 14%` error rate) that drains the error budget faster than the original incident.
- **Decision:**
  1. Model `self_heal_enabled` and `controller_name` on every `MeshObject` in the catalog.
  2. Place `SelfHealConflictGuard` inside the Chain of Responsibility Safety Chain (`backend/app/domain/remediation.py`): any direct cluster patch (`is_direct_patch=True`) against a self-healed object is refused with `409 GITOPS_SELF_HEAL_CONFLICT`, naming the controller.
  3. Execute remediations as a **GitOps Saga** (`gitops_revert` PR + Transactional Outbox event) with reverse compensation (`gitops.compensation`) on mid-saga failure, never direct cluster mutation.
- **Consequences:** Two controllers never fight over live state; Git remains the single source of truth.
