from django.urls import path
from . import views

app_name = "sakapansite"

urlpatterns = [
    path("", views.IndexView.as_view(), name="index"),
    path("detail/<int:pk>/", views.DetaView.as_view(), name="data-detail"),
    path("menu", views.MenuView.as_view(), name="menu"),
    path("privacy/", views.PrivacyView.as_view(), name="privacy"),
    path("api/contact/", views.contact_submit_api, name="contact-api"),
]
