import graphene

from app.data_access.control_data import ControllerControlOutput
from app.helpers.graphene_types import BaseSQLAlchemyObjectType
from app.models import ControllerUser


class ControllerUserOutput(BaseSQLAlchemyObjectType):
    class Meta:
        model = ControllerUser
        only_fields = ("id", "first_name", "last_name", "email", "greco_id")

    id = graphene.Field(
        graphene.Int,
        required=True,
        description="Identifiant Mobilic du contrôleur",
    )
    first_name = graphene.Field(
        graphene.String, required=True, description="Prénom"
    )
    last_name = graphene.Field(
        graphene.String, required=True, description="Nom"
    )
    email = graphene.Field(
        graphene.String,
        required=False,
        description="Adresse email",
    )
    greco_id = graphene.Field(
        graphene.String, required=False, description="Identifiant Greco"
    )
    is_ministry_of_interior = graphene.Field(
        graphene.Boolean,
        required=True,
        description="Contrôleur rattaché au Ministère de l'Intérieur",
    )
    is_ctt = graphene.Field(
        graphene.Boolean,
        required=True,
        description="Contrôleur rattaché au CTT (transport routier)",
    )
    is_central_administration = graphene.Field(
        graphene.Boolean,
        required=True,
        description="Contrôleur rattaché à une administration centrale "
        "(pas d'organisme de rattachement à sélectionner)",
    )

    def resolve_is_ministry_of_interior(self, info):
        return self.is_ministry_of_interior

    def resolve_is_ctt(self, info):
        return self.is_ctt

    def resolve_is_central_administration(self, info):
        return self.is_central_administration

    controls = graphene.Field(
        graphene.List(ControllerControlOutput),
        description="Liste des contrôles réalisés par le contrôleur",
        from_date=graphene.Date(
            required=False, description="Date de début de l'historique"
        ),
        to_date=graphene.Date(
            required=False, description="Date de fin de l'historique"
        ),
        controls_type=graphene.Argument(
            graphene.String, description="Type de contrôles souhaités"
        ),
        limit=graphene.Argument(
            graphene.Int, description="Nombre de contrôles maximum à remonter"
        ),
    )

    def resolve_controls(
        self,
        info,
        from_date=None,
        to_date=None,
        controls_type=None,
        limit=None,
    ):
        from app.models.queries import query_controls

        return query_controls(
            controller_user_id=self.id,
            start_time=from_date,
            end_time=to_date,
            controls_type=controls_type,
            limit=limit,
        ).all()

    organizational_address = graphene.Field(
        graphene.String,
        required=False,
        description="Adresse de l'organisation à laquelle est rattaché le contrôleur",
    )

    organizational_phone = graphene.Field(
        graphene.String,
        required=False,
        description="Numéro de téléphone de l'organisation à laquelle est rattaché le contrôleur",
    )

    def resolve_organizational_address(self, info):
        contact = self.organizational_unit_contact
        return contact.address if contact else None

    def resolve_organizational_phone(self, info):
        contact = self.organizational_unit_contact
        return contact.phone_number if contact else None

    organizational_unit_contact_id = graphene.Field(
        graphene.Int,
        required=False,
        description="Identifiant de l'organisme rattaché (null tant que non résolu)",
    )

    def resolve_organizational_unit_contact_id(self, info):
        return self.organizational_unit_contact_id
