from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import RechargeTransaction, Session, User, Wallet, WalletTransaction



class ViewOnlyAdmin(admin.ModelAdmin):
    """Money and session state must only change through consult.services (locks, ledger,
    state machine). Admin gets a read-only window so it can't bypass those rules."""
    show_full_result_count = False   # skips COUNT(*) on huge tables
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False



@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ("username", "role", "per_minute_rate", "is_active", "date_joined")
    list_filter = ("role", "is_active", "is_staff")
    search_fields = ("username", "email")
    fieldsets = BaseUserAdmin.fieldsets + (("Consultation", {"fields": ("role", "per_minute_rate")}),)
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ("Consultation", {"fields": ("role", "per_minute_rate")}),)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if not change:                                   # every user gets a wallet
            Wallet.objects.get_or_create(user=obj)


@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "balance", "updated_at")
    list_select_related = ("user",)
    search_fields = ("user__username",)
    raw_id_fields = ("user",)
    ordering = ("-updated_at",)


@admin.register(RechargeTransaction)
class RechargeTransactionAdmin(admin.ModelAdmin):
    list_display = ("reference", "user", "amount", "status", "created_at", "completed_at")
    list_select_related = ("user",)
    list_filter = ("status",)
    search_fields = ("reference", "user__username")
    raw_id_fields = ("user",)
    date_hierarchy = "created_at"
    ordering = ("-created_at",)


@admin.register(Session)
class SessionAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "provider", "status", "rate_per_minute", "billed_minutes",
                    "billed_amount", "ended_by", "end_reason", "created_at")
    list_select_related = ("user", "provider")
    list_filter = ("status", "ended_by", "end_reason")
    search_fields = ("user__username", "provider__username")
    raw_id_fields = ("user", "provider")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)


@admin.register(WalletTransaction)
class WalletTransactionAdmin(admin.ModelAdmin):
    """Append-only ledger."""
    list_display = ("id", "wallet", "kind", "amount", "balance_after", "session",
                    "minute_from", "minute_to", "recharge", "created_at")
    list_select_related = ("wallet__user",)
    list_filter = ("kind",)
    search_fields = ("wallet__user__username",)
    raw_id_fields = ("wallet", "session", "recharge")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)