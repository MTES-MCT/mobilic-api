import graphene

from app import db
from app.helpers.db import DateTimeStoredAsUTC
from app.helpers.graphene_types import BaseSQLAlchemyObjectType
from app.models.base import BaseModel


class Vehicle(BaseModel):
    registration_number = db.Column(db.TEXT, nullable=False)
    alias = db.Column(db.TEXT, nullable=True)

    company_id = db.Column(
        db.Integer, db.ForeignKey("company.id"), nullable=False
    )
    company = db.relationship("Company", backref="vehicles")

    terminated_at = db.Column(DateTimeStoredAsUTC, nullable=True)

    last_kilometer_reading = db.Column(db.Integer, nullable=True)

    __table_args__ = (
        db.UniqueConstraint(
            "company_id",
            "registration_number",
            name="unique_registration_numbers_among_company",
        ),
    )

    @property
    def name(self):
        return self.alias or self.registration_number

    @property
    def is_terminated(self):
        return self.terminated_at is not None


class VehicleOutput(BaseSQLAlchemyObjectType):
    class Meta:
        model = Vehicle

    name = graphene.Field(graphene.String)
    registration_number = graphene.Field(graphene.String)

    def resolve_registration_number(self, info):
        from app.domain.vehicle import format_registration_number

        return format_registration_number(self.registration_number)
