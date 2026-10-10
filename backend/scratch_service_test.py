from app.database.session import SessionLocal
from app.repositories.user_repository import UserRepository
from app.services.auth_service import (
    AuthService,
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
)

EMAIL = "service_test@example.com"
PASSWORD = "StrongPassword123!"

db = SessionLocal()
svc = AuthService()


def expect(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return True
    return False


try:
    user = svc.signup(db, "  Service_Test@Example.com ", PASSWORD)
    print("1 signup, email normalized:", user.email == EMAIL)
    print("2 duplicate rejected:", expect(EmailAlreadyRegisteredError, svc.signup, db, EMAIL, PASSWORD))

    _, access, refresh1 = svc.login(db, EMAIL, PASSWORD)
    print("3 login ok:", bool(access) and bool(refresh1))
    print("4 wrong password rejected:", expect(InvalidCredentialsError, svc.login, db, EMAIL, "wrong-password"))
    print("5 unknown email rejected:", expect(InvalidCredentialsError, svc.login, db, "nobody@example.com", PASSWORD))

    access2, refresh2 = svc.refresh(db, refresh1)
    print("6 refresh rotated:", refresh2 != refresh1)
    print("7 old refresh reuse rejected:", expect(InvalidRefreshTokenError, svc.refresh, db, refresh1))
    print("8 reuse killed new token too:", expect(InvalidRefreshTokenError, svc.refresh, db, refresh2))

    _, _, refresh3 = svc.login(db, EMAIL, PASSWORD)
    svc.logout(db, user.id, refresh3)
    print("9 refresh after logout rejected:", expect(InvalidRefreshTokenError, svc.refresh, db, refresh3))
    print("10 garbage token rejected:", expect(InvalidRefreshTokenError, svc.refresh, db, "garbage"))
finally:
    u = UserRepository().get_by_email(db, EMAIL)
    if u is not None:
        db.delete(u)
        db.commit()
        print("cleanup done")
    db.close()