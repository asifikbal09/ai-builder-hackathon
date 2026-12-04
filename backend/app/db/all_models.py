# Import SQLAlchemy models here so Alembic autogenerate discovers them.
from app.modules.catalog.models import (  # noqa: F401
    ChangeEvent,
    MeshObject,
    Service,
    SloBurnTier,
    SloConfig,
)
from app.modules.incidents.models import (  # noqa: F401
    AttributionEvidence,
    Incident,
    IncidentAttribution,
    IncidentBlastRadius,
)
from app.modules.ops.models import (  # noqa: F401
    AgentTrajectory,
    HistoryEvent,
    OperatorCorrection,
    OutboxEvent,
    SystemControl,
)
from app.modules.remediation.models import (  # noqa: F401
    IdempotencyKey,
    RemediationAction,
    RemediationPlan,
)
