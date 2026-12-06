from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("agentic_django", "0007_transient_text_batches")]

    operations = [
        migrations.AddField(
            model_name="agentrun",
            name="usage",
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
    ]
