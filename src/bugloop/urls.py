from django.urls import path

from . import views

app_name = "bugloop"

urlpatterns = [
    path("api/config/", views.config, name="config"),
    path("api/reports/", views.create_report, name="create"),
    path("t/<str:token>/", views.track, name="track"),
    path("t/<str:token>/reply/", views.reply, name="reply"),
    path("t/<str:token>/answer/", views.answer, name="answer"),
    path("t/<str:token>/stop/", views.stop, name="stop"),
    path("attachments/<uuid:pk>/", views.attachment, name="attachment"),
]
