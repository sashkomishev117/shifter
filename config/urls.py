from django.contrib import admin
from django.urls import path

from scheduling import views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('login/', views.login_view, name='login'),
    path('signup/', views.signup_view, name='signup'),
    path('logout/', views.logout_view, name='logout'),
    path('', views.weekly_schedule, name='weekly_schedule'),
    path('my-shifts/', views.my_shifts, name='my_shifts'),
    path('team/', views.team_management, name='team_management'),
    path('kiosk/', views.kiosk_clock, name='kiosk_clock'),
]