import time

from celery import Celery
import sentry_sdk

from app import app, db
from app.helpers.s3 import S3Client
from app.helpers.xls import generate_admin_export_file_from_chunks
from app.models import User, Export, Company
from app.models.export import ExportStatus, ExportType

celery = Celery(
    app.name,
    broker=app.config["CELERY_BROKER_URL"],
    include=[
        "app.jobs.break_alert",
        "app.jobs.notification_campaign",
        "app.services.intelligent_notifications",
        "app.jobs.emails.third_party_sync",
        "app.jobs.emails.detachment_request",
    ],
)
celery.conf.broker_transport_options = {"visibility_timeout": 7 * 3600}
celery.conf.worker_eta_task_limit = 10000
celery.conf.beat_schedule = {
    "deliver-due-intelligent-reminders": {
        "task": "app.services.intelligent_notifications.deliver_due_intelligent_reminders",
        "schedule": 60.0,
    },
    "schedule-intelligent-service-start-reminders": {
        "task": "app.services.intelligent_notifications.schedule_daily_service_start_reminders",
        "schedule": 60.0,
    },
}
celery.conf.task_routes = {
    "app.helpers.celery.async_export_excel": {"queue": "exports"},
}

DEFAULT_FILE_NAME = "rapport_activités"


@celery.task(acks_late=True, soft_time_limit=1200, time_limit=1320)
def async_export_excel(
    exporter_id,
    company_ids,
    chunks,
    file_name=DEFAULT_FILE_NAME,
    export_type=ExportType.EXCEL,
    export_id=None,
    control_format=False,
):
    with app.app_context():
        sentry_sdk.set_tag("feature", "excel_export")

        strategy = chunks[0].get("strategy") if chunks else None
        if strategy:
            sentry_sdk.set_tag("export_chunking_strategy", strategy)

        exporter = User.query.get(exporter_id)

        export = Export.query.get(export_id) if export_id else None
        if export is None:
            export = Export(
                user=exporter,
                export_type=export_type,
                context={
                    "exporter_id": exporter_id,
                    "company_ids": company_ids,
                    "chunks": chunks,
                    "strategy": strategy,
                },
            )
            db.session.add(export)
            db.session.commit()

        try:
            start_time = time.perf_counter()

            all_user_ids = set()
            for chunk in chunks:
                all_user_ids.update(chunk["user_ids"])
            users = User.query.filter(User.id.in_(all_user_ids)).all()
            companies = (
                db.session.query(Company)
                .filter(Company.id.in_(company_ids))
                .all()
            )

            file_content, content_type, file_name, file_size_bytes = (
                generate_admin_export_file_from_chunks(
                    chunks=chunks,
                    users=users,
                    companies=companies,
                    file_name=file_name,
                    control_format=control_format,
                )
            )
            end_time = time.perf_counter()
            export.file_size = file_size_bytes
            export.duration = (end_time - start_time) * 1000
            db.session.commit()

            db.session.refresh(export)
            if export.status == ExportStatus.CANCELLED:
                app.logger.warning(
                    f"Export {export.id} cancelled, aborting file upload"
                )
                return

            if not file_content:
                raise ValueError(f"Export {export.id} produced empty content")

            if app.config["EXPORT_STORAGE_BACKEND"] == "s3":
                path = f"exports/{exporter_id}/{export.id}"
                S3Client.upload_export(file_content, path, content_type)
                export.file_s3_path = path
            else:
                max_bytes = app.config["EXPORT_DB_MAX_SIZE_MB"] * 1024 * 1024
                if len(file_content) > max_bytes:
                    raise ValueError(
                        f"Export {export.id} too large for db storage: "
                        f"{len(file_content)} > {max_bytes} bytes"
                    )
                export.file_content = file_content

            export.status = ExportStatus.READY
            export.file_type = content_type
            export.file_name = file_name
            db.session.commit()

            app.logger.info(
                f"Export {export.id} completed: {file_name}, "
                f"{file_size_bytes / 1024:.1f} KB, {export.duration:.0f}ms"
            )

        except Exception as e:
            export.status = ExportStatus.FAILED
            db.session.commit()

            app.logger.error(
                f"Export {export.id} failed for user {exporter_id}",
                exc_info=True,
            )

            raise e
