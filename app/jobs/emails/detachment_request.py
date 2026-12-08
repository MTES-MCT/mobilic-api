from app import app, db, mailer
from app.helpers.celery import celery
from app.helpers.mail import InvalidEmailAddressError
from app.models import User
from app.models.employment import Employment


def release_detachment_cooldown(employment_id, sent_at):
    db.session.rollback()
    employment = Employment.query.get(employment_id)
    detachment_request = employment and employment.detachment_request
    if (
        detachment_request
        and detachment_request.get("last_sent_at") == sent_at
    ):
        employment.detachment_request = {
            **detachment_request,
            "last_sent_at": None,
        }
        db.session.commit()


# Waits 1, 2, 4, 8, 16, 32 then 60 min (x4) between attempts: ~5 hours,
# enough to cover a Mailjet maintenance
@celery.task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=60,
    retry_backoff_max=3600,
    retry_jitter=False,
    max_retries=10,
)
def send_detachment_email(
    self, employment_id, admin_id, sent_at, request_date=None
):
    """Send the detachment request (or relance, when request_date is set)
    to a single admin. One task per admin so that a retry never re-sends
    the email to admins who already received it."""
    with app.app_context():
        employment = Employment.query.get(employment_id)
        admin = User.query.get(admin_id)
        if not employment or not admin:
            return

        try:
            if request_date:
                mailer.send_detachment_relance_email(
                    employment, admin, request_date
                )
            else:
                mailer.send_detachment_request_email(employment, admin)
        except InvalidEmailAddressError:
            # Retrying won't fix an invalid address
            app.logger.warning(
                f"Invalid email address for admin {admin_id} (employment {employment_id})"
            )
        except Exception:
            if self.request.retries >= self.max_retries:
                release_detachment_cooldown(employment_id, sent_at)
            raise
