import graphene

from app.helpers.graphene_types import BaseSQLAlchemyObjectType, TimeStamp
from app.models.intelligent_notification import IntelligentNotificationEvent
from app.models.user import User


class IntelligentNotificationEventOutput(BaseSQLAlchemyObjectType):
    class Meta:
        model = IntelligentNotificationEvent
        only_fields = (
            "id",
            "kind",
            "status",
            "scheduled_for",
        )

    scheduled_for = TimeStamp()
    worker_name = graphene.String()

    def resolve_worker_name(self, info):
        worker = User.query.get((self.payload or {}).get("worker_user_id"))
        if worker and self.company_id in worker.current_company_ids:
            return worker.display_name
