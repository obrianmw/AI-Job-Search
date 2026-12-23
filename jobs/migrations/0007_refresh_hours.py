from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0006_quick_apply")]

    operations = [
        migrations.RenameField("preferences", "daily_search", "auto_refresh"),
        migrations.RemoveField("preferences", "search_hour"),
        migrations.AddField("preferences", "refresh_hours", models.IntegerField(default=3)),
    ]
