from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps


def discard_text_batches(
    apps: StateApps, schema_editor: BaseDatabaseSchemaEditor
) -> None:
    """Discard transient rows before removing the field that distinguishes them."""
    events = apps.get_model("agentic_django", "AgentEvent").objects.using(
        schema_editor.connection.alias,
    )
    events.filter(expires_at__isnull=False).delete()


class Migration(migrations.Migration):
    dependencies = [("agentic_django", "0009_run_final_output_source")]

    operations = [
        migrations.AddField(
            model_name="agentevent",
            name="expires_at",
            field=models.DateTimeField(db_index=True, editable=False, null=True),
        ),
        migrations.DeleteModel(name="AgentTextBatch"),
        migrations.RunPython(migrations.RunPython.noop, discard_text_batches),
    ]
