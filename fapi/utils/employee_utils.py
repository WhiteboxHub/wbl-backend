

from datetime import date
from fapi.db.database import SessionLocal
from fapi.db.models import EmployeeORM, AuthUserORM
from fapi.utils.table_fingerprint import generate_version_for_model
from fastapi import Response
from sqlalchemy.orm import Session
from sqlalchemy import func
from fapi.core.cache import cache_result, invalidate_cache


def clean_invalid_values(row: dict) -> dict:
    return {
        k: (None if v is None else v)
        for k, v in row.items()
        if k != "_sa_instance_state"
    }


@cache_result(ttl=300, prefix="employees")
def get_all_employees() -> list[dict]:
    with SessionLocal() as session:
        employees = (
            session.query(EmployeeORM)
            .order_by(EmployeeORM.startdate.desc())
            .all()
        )
        return [clean_invalid_values(emp.__dict__.copy()) for emp in employees]

@cache_result(ttl=300, prefix="employees_active_instructors")
def get_active_instructors() -> list[dict]:
    with SessionLocal() as session:
        employees = (
            session.query(EmployeeORM)
            .filter(EmployeeORM.status == 1, EmployeeORM.instructor == 1)
            .order_by(EmployeeORM.name.asc())
            .all()
        )
        return [clean_invalid_values(emp.__dict__.copy()) for emp in employees]

@cache_result(ttl=300, prefix="employees")
def get_employee_by_email(email: str):
    with SessionLocal() as session:
        employee = (
            session.query(EmployeeORM)
            .filter(EmployeeORM.email == email)
            .first()
        )
        if employee:
            return clean_invalid_values(employee.__dict__.copy())
        return None
    
def create_employee_db(employee_data: dict) -> EmployeeORM:
    invalidate_cache("employees")
    
    if not employee_data.get("startdate"):
        employee_data["startdate"] = date.today()

    with SessionLocal() as session:
        employee = EmployeeORM(**employee_data)
        session.add(employee)
        
        if employee.email and employee.status is not None:
            auth_user = session.query(AuthUserORM).filter(func.lower(AuthUserORM.uname) == func.lower(employee.email)).first()
            if auth_user:
                is_active_emp = int(employee.status) == 1
                auth_user.status = "active" if is_active_emp else "inactive"
                if is_active_emp:
                    cur_role = getattr(auth_user, "role", None)
                    if hasattr(cur_role, "value"):
                        cur_role = cur_role.value
                    cur_role_str = str(cur_role).lower().strip() if cur_role else ""
                    if cur_role_str in ("", "guest", "candidate"):
                        auth_user.role = "employee"

        session.commit()
        session.refresh(employee)
        return employee


def update_employee_db(employee_id: int, fields: dict) -> EmployeeORM:
    invalidate_cache("employees")
    with SessionLocal() as session:
        employee = session.query(EmployeeORM).filter(
            EmployeeORM.id == employee_id
        ).first()

        if not employee:
            raise ValueError("Employee not found")

        for key, value in fields.items():
            if hasattr(employee, key):
                setattr(employee, key, value)

        if "status" in fields or "email" in fields:
            if employee.email and employee.status is not None:
                auth_user = session.query(AuthUserORM).filter(func.lower(AuthUserORM.uname) == func.lower(employee.email)).first()
                if auth_user:
                    is_active_emp = int(employee.status) == 1
                    auth_user.status = "active" if is_active_emp else "inactive"
                    if is_active_emp:
                        cur_role = getattr(auth_user, "role", None)
                        if hasattr(cur_role, "value"):
                            cur_role = cur_role.value
                        cur_role_str = str(cur_role).lower().strip() if cur_role else ""
                        if cur_role_str in ("", "guest", "candidate"):
                            auth_user.role = "employee"
                    if auth_user.status == "inactive":
                        auth_user.refresh_token = None
                        auth_user.refresh_token_expiry = None

        session.commit()
        session.refresh(employee)
        return employee


def delete_employee_db(employee_id: int) -> None:
    invalidate_cache("employees")
    with SessionLocal() as session:
        employee = session.query(EmployeeORM).filter(
            EmployeeORM.id == employee_id
        ).first()

        if not employee:
            raise ValueError("Employee not found")

        session.delete(employee)
        session.commit()

def get_employees_version(db: Session) -> Response:
    return generate_version_for_model(db, EmployeeORM)
