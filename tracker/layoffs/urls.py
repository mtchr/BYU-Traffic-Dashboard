from django.urls import path

from . import views


urlpatterns = [
    path('', views.collection, name='layoff_collection'),
    path('<int:layoff_id>/cancel/', views.cancel, name='layoff_cancel'),
    path('<int:layoff_id>/replace/', views.replace, name='layoff_replace'),
]
