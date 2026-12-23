from .agents.llm import unavailable_message
from .models import Profile, Reply, ServerIncident, Task, Vacancy


def shell(request):
    return {
        "ai_problem": unavailable_message(),
        "working": Task.objects.filter(status__in=["queued", "running"]).count(),
        "applied_count": Vacancy.objects.applied().count(),
        "profile_ready": Profile.load().ready,
        "unread": Reply.objects.filter(seen=False).select_related("vacancy").order_by("-at")[:5],
        "incidents": ServerIncident.objects.filter(seen=False).order_by("-pk")[:3],
        "page": request.resolver_match.url_name if request.resolver_match else "",
    }
