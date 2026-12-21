"""маршруты первой версии публичного api"""

from fastapi import APIRouter

from app.api.v1.account_features import router as account_features_router
from app.api.v1.admin.boards import router as admin_boards_router
from app.api.v1.admin.ip_bans import router as admin_ip_bans_router
from app.api.v1.admin.posts import router as admin_posts_router
from app.api.v1.admin.reports import router as admin_reports_router
from app.api.v1.admin.settings import router as admin_settings_router
from app.api.v1.admin.threads import router as admin_threads_router
from app.api.v1.auth import router as auth_router
from app.api.v1.boards import router as boards_router
from app.api.v1.branding import router as branding_router
from app.api.v1.categories import router as categories_router
from app.api.v1.media import router as media_router
from app.api.v1.popular import router as popular_router
from app.api.v1.posting_claims import router as posting_claims_router
from app.api.v1.posts import router as posts_router
from app.api.v1.profiles import router as profiles_router
from app.api.v1.reports import router as reports_router
from app.api.v1.search import router as search_router
from app.api.v1.site import router as site_router
from app.api.v1.statistics import router as statistics_router
from app.api.v1.threads import router as threads_router

# все пользовательские маршруты первой версии начинаются с /api/v1
router = APIRouter(prefix="/api/v1")

# добавляем маршруты авторизации
router.include_router(auth_router)
router.include_router(account_features_router)
router.include_router(profiles_router)
# добавляем маршруты досок и тредов к первой версии api
router.include_router(boards_router)
router.include_router(branding_router)
router.include_router(site_router)
router.include_router(statistics_router)
router.include_router(categories_router)
router.include_router(posting_claims_router)
router.include_router(media_router)
router.include_router(threads_router)
router.include_router(posts_router)
router.include_router(reports_router)
router.include_router(popular_router)
router.include_router(search_router)
# добавляем административные маршруты
router.include_router(admin_boards_router)
router.include_router(admin_threads_router)
router.include_router(admin_posts_router)
router.include_router(admin_reports_router)
router.include_router(admin_settings_router)
router.include_router(admin_ip_bans_router)
