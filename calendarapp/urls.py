from django.urls import path
from . import views

app_name = "calendarapp"

urlpatterns = [
    path("re", views.calendar_view, name="calendar_view"),
    path("<int:year>/<int:month>/", views.calendar_view, name="calendar_view_month"),
    path("api/availability/", views.availability_api, name="availability-api"),
    path("api/reservations/", views.reservation_submit_api, name="reservation-submit-api"),
]
