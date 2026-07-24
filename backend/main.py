from fastapi import FastAPI, Depends, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, or_, and_, case
from datetime import datetime, date, timedelta
from typing import Optional, List
import models, schemas, auth
from database import engine, get_db, Base

Base.metadata.create_all(bind=engine)

app = FastAPI(title="高敏区域电子腕带闭环追踪平台 API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def startup_event():
    db = next(get_db())
    auth.init_default_user(db)
    _init_basic_data(db)
    _run_migrations(db)
    db.close()


def _run_migrations(db: Session):
    """Ensure any new columns exist on existing SQLite databases (create_all only creates missing tables),
    then backfill historical location/person snapshots for legacy records."""
    from sqlalchemy import text
    column_additions = {
        "wristbands": [
            ("initial_cabinet_id", "INTEGER"),
            ("initial_responsible_person_id", "INTEGER"),
        ],
        "issue_records": [
            ("cabinet_id", "INTEGER"),
            ("responsible_person_id", "INTEGER"),
        ],
        "return_records": [
            ("cabinet_id", "INTEGER"),
            ("responsible_person_id", "INTEGER"),
        ],
        "abnormal_records": [
            ("cabinet_id", "INTEGER"),
            ("responsible_person_id", "INTEGER"),
        ],
    }
    for table, cols in column_additions.items():
        existing = {row[1] for row in db.execute(text(f"PRAGMA table_info({table})")).fetchall()}
        for col_name, col_type in cols:
            if col_name not in existing:
                db.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}"))
    db.commit()
    _backfill_historical_locations(db)


def _backfill_historical_locations(db: Session):
    """Fill initial_cabinet_id/initial_responsible_person_id on legacy wristbands, and fill the
    cabinet_id/responsible_person_id snapshot on legacy issue/return/abnormal records according to
    where the wristband was at the moment of each event.

    Location timeline reconstruction (per wristband):
        - Starts at (initial_cabinet_id, initial_responsible_person_id)
        - Each *confirmed* transfer flips location to (to_cabinet_id, to_responsible_person_id) at confirmed_at.
        - Issue/return/abnormal events do NOT change wristband location.
    For legacy wristbands where initial_* is NULL, we infer: earliest confirmed transfer's from_cabinet/from_person
    if any, else the current cabinet_id/responsible_person_id.
    """
    # Step 1: backfill initial_* on wristbands where it's missing
    wbs = db.query(models.Wristband).all()
    for wb in wbs:
        if wb.initial_cabinet_id is not None and wb.initial_responsible_person_id is not None:
            continue
        earliest_xfer = db.query(models.WristbandTransfer).filter(
            models.WristbandTransfer.wristband_id == wb.id,
            models.WristbandTransfer.status == "已确认",
        ).order_by(models.WristbandTransfer.confirmed_at.asc()).first()
        if earliest_xfer:
            init_cab = earliest_xfer.from_cabinet_id if earliest_xfer.from_cabinet_id is not None else wb.cabinet_id
            init_person = earliest_xfer.from_responsible_person_id if earliest_xfer.from_responsible_person_id is not None else wb.responsible_person_id
        else:
            init_cab = wb.cabinet_id
            init_person = wb.responsible_person_id
        if wb.initial_cabinet_id is None:
            wb.initial_cabinet_id = init_cab
        if wb.initial_responsible_person_id is None:
            wb.initial_responsible_person_id = init_person
    db.commit()

    # Step 2: helper to resolve location at a given event time
    def location_at(wb_id, event_time):
        wb = db.query(models.Wristband).filter(models.Wristband.id == wb_id).first()
        if not wb:
            return None, None
        cab = wb.initial_cabinet_id
        person = wb.initial_responsible_person_id
        xfiers = db.query(models.WristbandTransfer).filter(
            models.WristbandTransfer.wristband_id == wb_id,
            models.WristbandTransfer.status == "已确认",
            models.WristbandTransfer.confirmed_at.isnot(None),
            models.WristbandTransfer.confirmed_at <= event_time,
        ).order_by(models.WristbandTransfer.confirmed_at.asc()).all()
        for x in xfiers:
            cab = x.to_cabinet_id
            person = x.to_responsible_person_id
        return cab, person

    # Step 3: fill snapshot on any legacy record with NULL cabinet_id
    for rec_model, time_col in [
        (models.IssueRecord, "issued_at"),
        (models.ReturnRecord, "returned_at"),
        (models.AbnormalRecord, "reported_at"),
    ]:
        pending = db.query(rec_model).filter(rec_model.cabinet_id.is_(None)).all()
        for r in pending:
            event_time = getattr(r, time_col)
            if event_time is None:
                continue
            cab, person = location_at(r.wristband_id, event_time)
            r.cabinet_id = cab
            r.responsible_person_id = person
    db.commit()


MAX_IMPORT_COUNT = 5000


def _coerce_int_id(value):
    """Coerce a string/int id coming from the frontend into an int, or None when empty."""
    if value is None or value == "" or value == "null":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"无效的关联ID：{value}")


def _validate_color_rule(db: Session, color_rule_id, field: str = "颜色规则"):
    cid = _coerce_int_id(color_rule_id)
    if cid is None:
        return None
    if not db.query(models.ColorRule).filter(models.ColorRule.id == cid).first():
        raise HTTPException(status_code=400, detail=f"{field}不存在：id={cid}")
    return cid


def _validate_cabinet(db: Session, cabinet_id, field: str = "前置点位"):
    cid = _coerce_int_id(cabinet_id)
    if cid is None:
        return None
    if not db.query(models.Cabinet).filter(models.Cabinet.id == cid).first():
        raise HTTPException(status_code=400, detail=f"{field}不存在：id={cid}")
    return cid


def _validate_person(db: Session, person_id, field: str = "值守责任人"):
    pid = _coerce_int_id(person_id)
    if pid is None:
        return None
    if not db.query(models.ResponsiblePerson).filter(models.ResponsiblePerson.id == pid).first():
        raise HTTPException(status_code=400, detail=f"{field}不存在：id={pid}")
    return pid


def _init_basic_data(db: Session):
    colors = [
        ("红色", "#DC2626", "核心区一级通行", "核心指挥区"),
        ("蓝色", "#2563EB", "设备区授权通行", "设备控制区"),
        ("绿色", "#16A34A", "运维值守通行", "运维保障区"),
        ("黄色", "#CA8A04", "临时审计访客", "临检通道"),
        ("紫色", "#9333EA", "涉密陪同通行", "封闭会商区"),
        ("橙色", "#EA580C", "应急支援通行", "应急通道"),
    ]
    for c in colors:
        if not db.query(models.ColorRule).filter(models.ColorRule.color == c[0]).first():
            db.add(models.ColorRule(color=c[0], color_hex=c[1], meaning=c[2], applicable_batches=c[3]))
    db.commit()

    cabinets = [("P-01", "北门前置发放点", 200), ("P-02", "东门应急核验点", 200), ("P-03", "设备区缓冲点", 150), ("P-04", "核心区撤防点", 100)]
    for code, loc, cap in cabinets:
        if not db.query(models.Cabinet).filter(models.Cabinet.code == code).first():
            db.add(models.Cabinet(code=code, location=loc, capacity=cap))
    db.commit()

    persons = [("张三", "13800138001", "核心安保组", "值守主管"), ("李四", "13800138002", "通行管控组", "现场核验员"), ("王五", "13800138003", "应急联动组", "联动负责人")]
    for name, phone, dept, pos in persons:
        if not db.query(models.ResponsiblePerson).filter(models.ResponsiblePerson.name == name).first():
            db.add(models.ResponsiblePerson(name=name, phone=phone, department=dept, position=pos))
    db.commit()


@app.get("/")
def root():
    return {"message": "高敏区域电子腕带闭环追踪平台 API", "status": "running"}


@app.post("/api/auth/login", response_model=schemas.Token)
def login(req: schemas.LoginRequest, db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.username == req.username).first()
    if not user or not auth.verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    access_token = auth.create_access_token(data={"sub": user.username, "role": user.role})
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "username": user.username,
        "role": user.role,
        "full_name": user.full_name
    }


@app.get("/api/auth/me", response_model=schemas.UserResponse)
def get_me(current_user: models.User = Depends(auth.get_current_user)):
    return current_user


@app.get("/api/color-rules", response_model=List[schemas.ColorRuleResponse])
def list_color_rules(db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    return db.query(models.ColorRule).all()


@app.post("/api/color-rules", response_model=schemas.ColorRuleResponse)
def create_color_rule(data: schemas.ColorRuleCreate, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    if db.query(models.ColorRule).filter(models.ColorRule.color == data.color).first():
        raise HTTPException(status_code=400, detail="颜色规则已存在")
    rule = models.ColorRule(**data.model_dump())
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


@app.get("/api/cabinets", response_model=List[schemas.CabinetResponse])
def list_cabinets(db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    return db.query(models.Cabinet).all()


@app.post("/api/cabinets", response_model=schemas.CabinetResponse)
def create_cabinet(data: schemas.CabinetCreate, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    if db.query(models.Cabinet).filter(models.Cabinet.code == data.code).first():
        raise HTTPException(status_code=400, detail="柜位编号已存在")
    c = models.Cabinet(**data.model_dump())
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


@app.get("/api/responsible-persons", response_model=List[schemas.ResponsiblePersonResponse])
def list_responsible_persons(db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    return db.query(models.ResponsiblePerson).all()


@app.post("/api/responsible-persons", response_model=schemas.ResponsiblePersonResponse)
def create_responsible_person(data: schemas.ResponsiblePersonCreate, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    p = models.ResponsiblePerson(**data.model_dump())
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


@app.get("/api/batches", response_model=List[schemas.BatchResponse])
def list_batches(db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    batches = db.query(models.Batch).all()
    result = []
    for b in batches:
        actual_count = db.query(func.count(models.Wristband.id)).filter(models.Wristband.batch_id == b.id).scalar() or 0
        if b.total_quantity != actual_count:
            b.total_quantity = actual_count
        resp = schemas.BatchResponse.model_validate(b)
        resp.wristband_count = actual_count
        result.append(resp)
    db.commit()
    return result


@app.post("/api/batches", response_model=schemas.BatchResponse)
def create_batch(data: schemas.BatchCreate, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    if db.query(models.Batch).filter(models.Batch.batch_code == data.batch_code).first():
        raise HTTPException(status_code=400, detail="批次编号已存在")
    payload = data.model_dump()
    payload["color_rule_id"] = _validate_color_rule(db, data.color_rule_id)
    payload["cabinet_id"] = _validate_cabinet(db, data.cabinet_id)
    payload["responsible_person_id"] = _validate_person(db, data.responsible_person_id)
    payload["total_quantity"] = 0
    b = models.Batch(**payload)
    db.add(b)
    db.commit()
    db.refresh(b)
    resp = schemas.BatchResponse.model_validate(b)
    resp.wristband_count = 0
    return resp


@app.get("/api/batches/{batch_id}", response_model=schemas.BatchResponse)
def get_batch(batch_id: int, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    b = db.query(models.Batch).filter(models.Batch.id == batch_id).first()
    if not b:
        raise HTTPException(status_code=404, detail="批次不存在")
    actual_count = db.query(func.count(models.Wristband.id)).filter(models.Wristband.batch_id == b.id).scalar() or 0
    if b.total_quantity != actual_count:
        b.total_quantity = actual_count
        db.commit()
    resp = schemas.BatchResponse.model_validate(b)
    resp.wristband_count = actual_count
    return resp


@app.put("/api/batches/{batch_id}", response_model=schemas.BatchResponse)
def update_batch(batch_id: int, data: schemas.BatchUpdate, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    b = db.query(models.Batch).filter(models.Batch.id == batch_id).first()
    if not b:
        raise HTTPException(status_code=404, detail="批次不存在")
    updates = data.model_dump(exclude_unset=True)
    if "color_rule_id" in updates:
        updates["color_rule_id"] = _validate_color_rule(db, updates["color_rule_id"])
    if "cabinet_id" in updates:
        updates["cabinet_id"] = _validate_cabinet(db, updates["cabinet_id"])
    if "responsible_person_id" in updates:
        updates["responsible_person_id"] = _validate_person(db, updates["responsible_person_id"])
    for k, v in updates.items():
        setattr(b, k, v)
    db.commit()
    db.refresh(b)
    return b


@app.delete("/api/batches/{batch_id}")
def delete_batch(batch_id: int, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    b = db.query(models.Batch).filter(models.Batch.id == batch_id).first()
    if not b:
        raise HTTPException(status_code=404, detail="批次不存在")
    wb_count = db.query(func.count(models.Wristband.id)).filter(models.Wristband.batch_id == batch_id).scalar()
    if wb_count > 0:
        raise HTTPException(status_code=400, detail="批次下存在手环，无法删除")
    db.delete(b)
    db.commit()
    return {"message": "删除成功"}


@app.post("/api/wristbands/import")
def import_wristbands(data: schemas.WristbandImport, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    batch = db.query(models.Batch).filter(models.Batch.id == data.batch_id).first()
    if not batch:
        raise HTTPException(status_code=404, detail="批次不存在")

    if batch.color_rule_id:
        color_rule = db.query(models.ColorRule).filter(models.ColorRule.id == batch.color_rule_id).first()
        if color_rule and color_rule.color != data.color:
            raise HTTPException(status_code=400, detail=f"颜色规则不匹配：批次指定颜色为「{color_rule.color}」，当前导入颜色为「{data.color}」")

    cabinet_id = _validate_cabinet(db, data.cabinet_id) if data.cabinet_id not in (None, "") else batch.cabinet_id
    responsible_person_id = _validate_person(db, data.responsible_person_id) if data.responsible_person_id not in (None, "") else batch.responsible_person_id

    start_num = _extract_number(data.start_serial)
    prefix = _extract_prefix(data.start_serial)
    start_pad = _extract_pad_width(data.start_serial)
    if start_num is None:
        raise HTTPException(status_code=400, detail="起始编号必须包含数字序号")

    if data.end_serial:
        end_prefix = _extract_prefix(data.end_serial)
        end_num = _extract_number(data.end_serial)
        end_pad = _extract_pad_width(data.end_serial)
        if end_num is None:
            raise HTTPException(status_code=400, detail="结束编号必须包含数字序号")
        if end_prefix != prefix:
            raise HTTPException(status_code=400, detail="起始编号与结束编号前缀必须一致")
        if end_num < start_num:
            raise HTTPException(status_code=400, detail="结束编号不能小于起始编号")
        count = end_num - start_num + 1
        pad_width = max(start_pad, end_pad, len(str(end_num)))
    elif data.count:
        count = data.count
        pad_width = max(start_pad, len(str(start_num + count - 1)))
    else:
        count = 1
        pad_width = start_pad

    if count <= 0:
        raise HTTPException(status_code=400, detail="导入数量必须大于0")
    if count > MAX_IMPORT_COUNT:
        raise HTTPException(status_code=400, detail=f"单次导入数量不能超过 {MAX_IMPORT_COUNT} 条")

    existing_serials = {s for (s,) in db.query(models.Wristband.serial_number).filter(
        models.Wristband.serial_number.in_([
            f"{prefix}{start_num + i:0{pad_width}d}" for i in range(count)
        ])
    ).all()}

    imported = 0
    duplicates = 0
    for i in range(count):
        serial = f"{prefix}{start_num + i:0{pad_width}d}"
        if serial in existing_serials:
            duplicates += 1
            continue
        wb = models.Wristband(
            serial_number=serial,
            batch_id=data.batch_id,
            color=data.color,
            cabinet_id=cabinet_id,
            responsible_person_id=responsible_person_id,
            initial_cabinet_id=cabinet_id,
            initial_responsible_person_id=responsible_person_id,
            expected_return_date=data.expected_return_date,
            status="待发放"
        )
        db.add(wb)
        imported += 1

    batch.total_quantity = db.query(func.count(models.Wristband.id)).filter(
        models.Wristband.batch_id == batch.id
    ).scalar() or 0
    db.commit()
    return {"imported": imported, "skipped_duplicates": duplicates, "batch_total": batch.total_quantity}


def _extract_number(s: str):
    num_str = "".join([c for c in s if c.isdigit()])
    return int(num_str) if num_str else None


def _extract_prefix(s: str):
    return "".join([c for c in s if not c.isdigit()]) or "WB"


def _extract_pad_width(s: str) -> int:
    """Return the number of digit characters in the serial string (preserves leading-zero width)."""
    return len("".join([c for c in s if c.isdigit()]))


def _overdue_filter(today: date):
    return and_(
        models.Wristband.status.in_(["已发放", "异常观察"]),
        models.Wristband.returned_at.is_(None),
        models.Wristband.expected_return_date.isnot(None),
        models.Wristband.expected_return_date < today
    )


def _is_overdue(wb: models.Wristband, today: date):
    return (
        wb.status in ["已发放", "异常观察"]
        and wb.returned_at is None
        and wb.expected_return_date is not None
        and wb.expected_return_date < today
    )


@app.get("/api/wristbands")
def list_wristbands(
    batch_id: Optional[int] = None,
    batch_code: Optional[str] = None,
    color: Optional[str] = None,
    responsible_person_id: Optional[int] = None,
    status: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    abnormal_only: Optional[bool] = None,
    overdue_only: Optional[bool] = None,
    search: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    _=Depends(auth.get_current_user)
):
    query = db.query(models.Wristband).join(models.Batch, models.Wristband.batch_id == models.Batch.id, isouter=True)

    if batch_id:
        query = query.filter(models.Wristband.batch_id == batch_id)
    if batch_code:
        query = query.filter(models.Batch.batch_code.contains(batch_code))
    if color:
        query = query.filter(models.Wristband.color == color)
    if responsible_person_id:
        query = query.filter(models.Wristband.responsible_person_id == responsible_person_id)
    if status:
        query = query.filter(models.Wristband.status == status)
    if abnormal_only:
        query = query.filter(models.Wristband.abnormal_flag == True)
    if overdue_only:
        today = date.today()
        query = query.filter(_overdue_filter(today))
    if search:
        query = query.filter(or_(
            models.Wristband.serial_number.contains(search),
            models.Wristband.recipient_name.contains(search),
            models.Wristband.recipient_phone.contains(search)
        ))
    if date_from:
        query = query.filter(models.Wristband.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.filter(models.Wristband.created_at <= datetime.combine(date_to, datetime.max.time()))

    total = query.count()
    items = query.order_by(models.Wristband.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()

    today = date.today()
    result = []
    for wb in items:
        resp = schemas.WristbandResponse.model_validate(wb)
        if wb.batch:
            resp.batch_code = wb.batch.batch_code
            resp.batch_name = wb.batch.name
        if wb.cabinet:
            resp.cabinet_code = wb.cabinet.code
        if wb.responsible_person:
            resp.responsible_person_name = wb.responsible_person.name
        is_overdue = _is_overdue(wb, today)
        resp.is_overdue = is_overdue
        resp.days_overdue = (today - wb.expected_return_date).days if is_overdue and wb.expected_return_date else 0
        result.append(resp)

    return {"total": total, "page": page, "page_size": page_size, "items": result}


@app.post("/api/wristbands/issue")
def issue_wristband(data: schemas.IssueWristbandRequest, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    wb = db.query(models.Wristband).filter(models.Wristband.serial_number == data.serial_number).first()
    if not wb:
        raise HTTPException(status_code=404, detail="手环不存在")

    if wb.status == "已发放":
        raise HTTPException(status_code=400, detail="该手环已发放，不能重复发放")
    if wb.status == "异常观察":
        raise HTTPException(status_code=400, detail="该手环处于异常观察状态，不得再次入场")
    if wb.status == "停用":
        raise HTTPException(status_code=400, detail="该手环已停用，无法发放")
    if wb.status == "待回收确认":
        raise HTTPException(status_code=400, detail="该手环已提交离场登记，等待二次复核，不得重复授权")

    batch = db.query(models.Batch).filter(models.Batch.id == wb.batch_id).first()
    if batch and batch.color_rule_id:
        color_rule = db.query(models.ColorRule).filter(models.ColorRule.id == batch.color_rule_id).first()
        if color_rule and color_rule.color != wb.color:
            raise HTTPException(status_code=400, detail=f"颜色与批次规则不匹配：批次要求「{color_rule.color}」，手环为「{wb.color}」")

    now = datetime.utcnow()
    wb.status = "已发放"
    wb.recipient_name = data.recipient_name
    wb.recipient_phone = data.recipient_phone
    wb.recipient_id_card = data.recipient_id_card
    wb.issued_at = now
    wb.returned_at = None
    wb.expected_return_date = data.expected_return_date
    wb.abnormal_flag = False
    wb.abnormal_type = None
    wb.remark = data.remark

    record = models.IssueRecord(
        wristband_id=wb.id,
        recipient_name=data.recipient_name,
        recipient_phone=data.recipient_phone,
        recipient_id_card=data.recipient_id_card,
        issue_person_id=current_user.id,
        issue_person_name=current_user.full_name or current_user.username,
        issue_location=data.issue_location,
        expected_return_date=data.expected_return_date,
        cabinet_id=wb.cabinet_id,
        responsible_person_id=wb.responsible_person_id,
        remark=data.remark,
        issued_at=now
    )
    db.add(record)
    db.commit()
    return {"message": "准入授权成功", "serial_number": wb.serial_number, "status": wb.status}


@app.post("/api/wristbands/return")
def return_wristband(data: schemas.ReturnWristbandRequest, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    wb = db.query(models.Wristband).filter(models.Wristband.serial_number == data.serial_number).first()
    if not wb:
        raise HTTPException(status_code=404, detail="手环不存在")
    if wb.status not in ["已发放", "异常观察"]:
        raise HTTPException(status_code=400, detail=f"凭证当前状态为「{wb.status}」，无法执行离场登记")

    pending = db.query(models.ReturnRecord).filter(
        models.ReturnRecord.wristband_id == wb.id,
        models.ReturnRecord.confirmed == False
    ).first()
    if pending:
        raise HTTPException(status_code=400, detail="该凭证已存在待复核的离场记录，请勿重复登记")

    now = datetime.utcnow()
    wb.status = "待回收确认"

    record = models.ReturnRecord(
        wristband_id=wb.id,
        return_person_id=current_user.id,
        return_person_name=current_user.full_name or current_user.username,
        return_location=data.return_location,
        condition=data.condition,
        cabinet_id=wb.cabinet_id,
        responsible_person_id=wb.responsible_person_id,
        remark=data.remark,
        returned_at=now,
        confirmed=False
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return {"message": "离场登记成功，等待复核", "return_record_id": record.id, "status": wb.status}


@app.post("/api/wristbands/confirm-return")
def confirm_return(data: schemas.ConfirmReturnRequest, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    record = db.query(models.ReturnRecord).filter(models.ReturnRecord.id == data.return_record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="离场记录不存在")
    if record.confirmed:
        raise HTTPException(status_code=400, detail="该离场记录已复核")

    wb = db.query(models.Wristband).filter(models.Wristband.id == record.wristband_id).first()
    if not wb:
        raise HTTPException(status_code=404, detail="关联手环不存在")

    now = datetime.utcnow()
    record.confirmed = True
    record.confirmed_by = current_user.full_name or current_user.username
    record.confirmed_at = now
    if data.remark:
        record.remark = (record.remark or "") + " | 确认备注：" + data.remark

    remaining_unhandled = db.query(func.count(models.AbnormalRecord.id)).filter(
        models.AbnormalRecord.wristband_id == wb.id,
        models.AbnormalRecord.handled == False
    ).scalar() or 0

    if record.condition == "损坏" or record.condition == "遗失":
        wb.status = "异常观察"
        wb.abnormal_flag = True
        wb.abnormal_type = f"回收{record.condition}"
        if record.condition == "损坏":
            wb.returned_at = record.returned_at
        else:
            wb.returned_at = None
        abnormal_desc = f"回收时确认手环{record.condition}"
        if record.remark:
            abnormal_desc += f"。备注：{record.remark}"
        abnormal_record = models.AbnormalRecord(
            wristband_id=wb.id,
            abnormal_type=f"回收{record.condition}",
            description=abnormal_desc,
            missing_explanation=record.remark if record.condition == "遗失" else None,
            reporter_id=current_user.id,
            reporter_name=current_user.full_name or current_user.username,
            cabinet_id=record.cabinet_id,
            responsible_person_id=record.responsible_person_id,
            reported_at=now,
            handled=False
        )
        db.add(abnormal_record)
    else:
        wb.status = "已回收"
        wb.returned_at = record.returned_at
        if remaining_unhandled == 0:
            wb.abnormal_flag = False
            wb.abnormal_type = None

    db.commit()
    return {"message": "离场复核完成", "status": wb.status}


@app.post("/api/wristbands/report-abnormal")
def report_abnormal(data: schemas.ReportAbnormalRequest, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    wb = db.query(models.Wristband).filter(models.Wristband.serial_number == data.serial_number).first()
    if not wb:
        raise HTTPException(status_code=404, detail="手环不存在")

    if data.abnormal_type == "遗失" and (not data.missing_explanation or not data.missing_explanation.strip()):
        raise HTTPException(status_code=400, detail="遗失类型必须填写缺失说明")

    now = datetime.utcnow()
    wb.status = "异常观察"
    wb.abnormal_flag = True
    wb.abnormal_type = data.abnormal_type
    if data.missing_explanation:
        wb.remark = (wb.remark or "") + " | 缺失说明：" + data.missing_explanation

    record = models.AbnormalRecord(
        wristband_id=wb.id,
        abnormal_type=data.abnormal_type,
        description=data.description,
        missing_explanation=data.missing_explanation,
        reporter_id=current_user.id,
        reporter_name=current_user.full_name or current_user.username,
        cabinet_id=wb.cabinet_id,
        responsible_person_id=wb.responsible_person_id,
        reported_at=now,
        handled=False
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return {"message": "异常已记录", "abnormal_record_id": record.id, "status": wb.status}


# 风险处置允许流转到的目标状态：必须走标准授权/归还流程的状态（已发放/待回收确认/已回收）禁止直接通过风险处置设置
ALLOWED_ABNORMAL_RESOLUTION_STATUSES = ["待发放", "异常观察", "停用"]


@app.post("/api/wristbands/handle-abnormal")
def handle_abnormal(data: schemas.HandleAbnormalRequest, db: Session = Depends(get_db), current_user: models.User = Depends(auth.get_current_user)):
    record = db.query(models.AbnormalRecord).filter(models.AbnormalRecord.id == data.abnormal_record_id).first()
    if not record:
        raise HTTPException(status_code=404, detail="异常记录不存在")
    if record.handled:
        raise HTTPException(status_code=400, detail="该异常已处理")

    wb = db.query(models.Wristband).filter(models.Wristband.id == record.wristband_id).first()
    now = datetime.utcnow()
    record.handled = True
    record.handler_id = current_user.id
    record.handler_name = current_user.full_name or current_user.username
    record.handled_at = now
    record.handling_result = data.handling_result

    remaining_unhandled = db.query(func.count(models.AbnormalRecord.id)).filter(
        models.AbnormalRecord.wristband_id == wb.id,
        models.AbnormalRecord.handled == False,
        models.AbnormalRecord.id != record.id
    ).scalar() or 0

    target_status = data.change_status_to
    if target_status:
        if target_status not in ALLOWED_ABNORMAL_RESOLUTION_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"风险处置不允许直接将状态改为「{target_status}」，请通过准入授权或离场复核等标准流程操作"
            )
        if target_status != "异常观察" and remaining_unhandled > 0:
            raise HTTPException(
                status_code=400,
                detail=f"该凭证仍有 {remaining_unhandled} 条未处理风险事件，无法解除风险观察"
            )
        wb.status = target_status
    else:
        if remaining_unhandled > 0:
            wb.status = "异常观察"
        else:
            wb.status = "异常观察"

    if wb.status == "异常观察" or remaining_unhandled > 0:
        wb.abnormal_flag = True
    else:
        wb.abnormal_flag = False
        if wb.status == "待发放":
            wb.abnormal_type = None

    db.commit()
    return {"message": "风险事件处置完成", "status": wb.status}


@app.get("/api/wristbands/transferable", response_model=List[schemas.TransferableWristbandResponse])
def list_transferable_wristbands(
    serial_number: Optional[str] = None,
    batch_id: Optional[int] = None,
    color: Optional[str] = None,
    cabinet_id: Optional[int] = None,
    search: Optional[str] = None,
    db: Session = Depends(get_db),
    _=Depends(auth.get_current_user)
):
    query = db.query(models.Wristband).join(models.Batch, models.Wristband.batch_id == models.Batch.id, isouter=True)
    query = query.filter(models.Wristband.status == "待发放")

    if serial_number:
        query = query.filter(models.Wristband.serial_number.contains(serial_number))
    if batch_id:
        query = query.filter(models.Wristband.batch_id == batch_id)
    if color:
        query = query.filter(models.Wristband.color == color)
    if cabinet_id:
        query = query.filter(models.Wristband.cabinet_id == cabinet_id)
    if search:
        query = query.filter(models.Wristband.serial_number.contains(search))

    items = query.order_by(models.Wristband.created_at.desc()).limit(500).all()

    result = []
    for wb in items:
        resp = schemas.TransferableWristbandResponse.model_validate(wb)
        if wb.batch:
            resp.batch_code = wb.batch.batch_code
        if wb.cabinet:
            resp.cabinet_code = wb.cabinet.code
        if wb.responsible_person:
            resp.responsible_person_name = wb.responsible_person.name
        result.append(resp)
    return result


@app.get("/api/wristbands/{serial}", response_model=schemas.WristbandResponse)
def get_wristband(serial: str, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    wb = db.query(models.Wristband).filter(models.Wristband.serial_number == serial).first()
    if not wb:
        raise HTTPException(status_code=404, detail="手环不存在")
    resp = schemas.WristbandResponse.model_validate(wb)
    if wb.batch:
        resp.batch_code = wb.batch.batch_code
        resp.batch_name = wb.batch.name
    if wb.cabinet:
        resp.cabinet_code = wb.cabinet.code
    if wb.responsible_person:
        resp.responsible_person_name = wb.responsible_person.name
    today = date.today()
    is_overdue = _is_overdue(wb, today)
    resp.is_overdue = is_overdue
    resp.days_overdue = (today - wb.expected_return_date).days if is_overdue and wb.expected_return_date else 0
    return resp


@app.get("/api/issue-records", response_model=List[schemas.IssueRecordResponse])
def list_issue_records(
    batch_id: Optional[int] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    db: Session = Depends(get_db),
    _=Depends(auth.get_current_user)
):
    query = db.query(models.IssueRecord).join(
        models.Wristband, models.IssueRecord.wristband_id == models.Wristband.id
    ).options(
        joinedload(models.IssueRecord.cabinet),
        joinedload(models.IssueRecord.responsible_person),
    )
    if batch_id:
        query = query.filter(models.Wristband.batch_id == batch_id)
    if date_from:
        query = query.filter(models.IssueRecord.issued_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.filter(models.IssueRecord.issued_at <= datetime.combine(date_to, datetime.max.time()))
    records = query.order_by(models.IssueRecord.issued_at.desc()).limit(200).all()
    result = []
    for r in records:
        resp = schemas.IssueRecordResponse.model_validate(r)
        resp.serial_number = r.wristband.serial_number if r.wristband else None
        if r.cabinet:
            resp.cabinet_code = r.cabinet.code
        if r.responsible_person:
            resp.responsible_person_name = r.responsible_person.name
        result.append(resp)
    return result


@app.get("/api/return-records", response_model=List[schemas.ReturnRecordResponse])
def list_return_records(
    confirmed: Optional[bool] = None,
    db: Session = Depends(get_db),
    _=Depends(auth.get_current_user)
):
    query = db.query(models.ReturnRecord).options(
        joinedload(models.ReturnRecord.wristband),
        joinedload(models.ReturnRecord.cabinet),
        joinedload(models.ReturnRecord.responsible_person),
    )
    if confirmed is not None:
        query = query.filter(models.ReturnRecord.confirmed == confirmed)
    records = query.order_by(models.ReturnRecord.returned_at.desc()).limit(200).all()
    today = date.today()
    result = []
    for r in records:
        resp = schemas.ReturnRecordResponse.model_validate(r)
        wb = r.wristband
        if wb:
            resp.serial_number = wb.serial_number
            resp.recipient_name = wb.recipient_name
            resp.expected_return_date = wb.expected_return_date
            if r.cabinet:
                resp.cabinet_code = r.cabinet.code
            elif wb.cabinet:
                resp.cabinet_code = wb.cabinet.code
            if r.responsible_person:
                resp.responsible_person_name = r.responsible_person.name
            elif wb.responsible_person:
                resp.responsible_person_name = wb.responsible_person.name
            if not r.confirmed:
                overdue = _is_overdue(wb, today)
                if not overdue and wb.expected_return_date and r.returned_at.date() > wb.expected_return_date:
                    overdue = True
                resp.is_overdue = overdue
                if overdue and wb.expected_return_date:
                    resp.days_overdue = (r.returned_at.date() - wb.expected_return_date).days
                else:
                    resp.days_overdue = (today - wb.expected_return_date).days if overdue and wb.expected_return_date else 0
        result.append(resp)
    return result


@app.get("/api/abnormal-records", response_model=List[schemas.AbnormalRecordResponse])
def list_abnormal_records(
    handled: Optional[bool] = None,
    overdue_only: Optional[bool] = None,
    db: Session = Depends(get_db),
    _=Depends(auth.get_current_user)
):
    query = db.query(models.AbnormalRecord).options(
        joinedload(models.AbnormalRecord.wristband),
        joinedload(models.AbnormalRecord.cabinet),
        joinedload(models.AbnormalRecord.responsible_person),
    )
    if handled is not None:
        query = query.filter(models.AbnormalRecord.handled == handled)
    if overdue_only:
        today = date.today()
        overdue_wb_ids = db.query(models.Wristband.id).filter(_overdue_filter(today)).subquery()
        query = query.filter(models.AbnormalRecord.wristband_id.in_(overdue_wb_ids))
    records = query.order_by(models.AbnormalRecord.reported_at.desc()).limit(200).all()
    today = date.today()
    result = []
    for r in records:
        resp = schemas.AbnormalRecordResponse.model_validate(r)
        wb = r.wristband
        if wb:
            resp.serial_number = wb.serial_number
            if r.cabinet:
                resp.cabinet_code = r.cabinet.code
            elif wb.cabinet:
                resp.cabinet_code = wb.cabinet.code
            if r.responsible_person:
                resp.responsible_person_name = r.responsible_person.name
            elif wb.responsible_person:
                resp.responsible_person_name = wb.responsible_person.name
            is_overdue = _is_overdue(wb, today)
            resp.is_overdue = is_overdue
            resp.days_overdue = (today - wb.expected_return_date).days if is_overdue and wb.expected_return_date else 0
        result.append(resp)
    return result


@app.get("/api/statistics", response_model=schemas.StatisticsResponse)
def get_statistics(db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    total_batches = db.query(func.count(models.Batch.id)).scalar()
    total_wb = db.query(func.count(models.Wristband.id)).scalar()

    status_counts = dict(db.query(models.Wristband.status, func.count(models.Wristband.id))
                         .group_by(models.Wristband.status).all())

    color_rows = db.query(
        models.Wristband.color,
        func.count(models.Wristband.id)
    ).group_by(models.Wristband.color).all()
    color_map = {c.color: c.color_hex for c in db.query(models.ColorRule).all()}
    color_distribution = []
    for color, cnt in color_rows:
        color_distribution.append(schemas.ColorDistributionItem(
            color=color,
            color_hex=color_map.get(color, "#6B7280"),
            count=cnt,
            percentage=round(cnt / total_wb * 100, 2) if total_wb > 0 else 0
        ))

    today = date.today()
    issued_query = db.query(models.Wristband).filter(models.Wristband.status == "已发放")
    issued_count = issued_query.count()
    returned_timely = 0
    total_returned_in_period = 0
    recovery_trend = []

    window_start = datetime.combine(today - timedelta(days=6), datetime.min.time())
    window_end = datetime.combine(today, datetime.max.time())
    rets_in_window = db.query(models.ReturnRecord).filter(
        and_(models.ReturnRecord.returned_at >= window_start, models.ReturnRecord.returned_at <= window_end)
    ).all()
    wb_ids_in_window = list({r.wristband_id for r in rets_in_window})
    issues_for_wbs = []
    if wb_ids_in_window:
        issues_for_wbs = db.query(models.IssueRecord).filter(
            models.IssueRecord.wristband_id.in_(wb_ids_in_window)
        ).order_by(models.IssueRecord.issued_at.asc()).all()
    issues_by_wb = {}
    for ir in issues_for_wbs:
        issues_by_wb.setdefault(ir.wristband_id, []).append(ir)

    def _matching_expected(wb_id, return_time):
        """Find the expected_return_date of the most recent issue before return_time (historical snapshot)."""
        issues = issues_by_wb.get(wb_id, [])
        chosen = None
        for ir in issues:
            if ir.issued_at <= return_time:
                chosen = ir
            else:
                break
        return chosen.expected_return_date if chosen else None

    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        day_start = datetime.combine(d, datetime.min.time())
        day_end = datetime.combine(d, datetime.max.time())
        day_issued = db.query(func.count(models.IssueRecord.id)).filter(
            and_(models.IssueRecord.issued_at >= day_start, models.IssueRecord.issued_at <= day_end)
        ).scalar() or 0
        day_rets = [r for r in rets_in_window if day_start <= r.returned_at <= day_end]
        day_returned = len(day_rets)
        timely = 0
        for r in day_rets:
            expected = _matching_expected(r.wristband_id, r.returned_at)
            if expected is not None and r.returned_at.date() <= expected:
                timely += 1
        returned_timely += timely
        total_returned_in_period += day_returned
        recovery_trend.append(schemas.RecoveryRateItem(
            date=str(d),
            issued_count=day_issued,
            returned_count=day_returned,
            timely_count=timely,
            timely_rate=round(timely / day_returned * 100, 2) if day_returned > 0 else 0
        ))
    recovery_timely_rate = round(returned_timely / total_returned_in_period * 100, 2) if total_returned_in_period > 0 else 0

    rp_rows = db.query(
        models.ResponsiblePerson.id,
        models.ResponsiblePerson.name,
        func.count(models.Wristband.id).filter(models.Wristband.status == "已发放"),
        func.count(models.Wristband.id).filter(models.Wristband.status == "已回收"),
        func.count(models.Wristband.id).filter(models.Wristband.abnormal_flag == True)
    ).outerjoin(models.Wristband, models.ResponsiblePerson.id == models.Wristband.responsible_person_id
    ).group_by(models.ResponsiblePerson.id).all()
    responsible_load = [schemas.ResponsibleLoadItem(
        person_id=r[0], person_name=r[1], issued_count=r[2] or 0, returned_count=r[3] or 0, abnormal_count=r[4] or 0
    ) for r in rp_rows]

    pending_return_confirm = db.query(func.count(models.ReturnRecord.id)).filter(models.ReturnRecord.confirmed == False).scalar() or 0
    pending_abnormal = db.query(func.count(models.AbnormalRecord.id)).filter(models.AbnormalRecord.handled == False).scalar() or 0
    overdue_return = db.query(func.count(models.Wristband.id)).filter(
        _overdue_filter(today)
    ).scalar() or 0

    pending_items = schemas.PendingItem(
        type="待处理汇总",
        count=pending_return_confirm + pending_abnormal + overdue_return,
        items=[
            {"type": "待回收确认", "count": pending_return_confirm},
            {"type": "待处理异常", "count": pending_abnormal},
            {"type": "逾期未回收", "count": overdue_return},
        ]
    )

    hf_rows = db.query(
        models.Wristband.recipient_name,
        func.count(models.Wristband.id),
        func.group_concat(models.Wristband.serial_number)
    ).filter(
        and_(models.Wristband.recipient_name.isnot(None), models.Wristband.abnormal_flag == True,
             or_(
                 models.Wristband.abnormal_type == "遗失",
                 models.Wristband.abnormal_type.contains("缺失"),
                 models.Wristband.abnormal_type.contains("遗失"),
                 models.Wristband.abnormal_type.contains("损坏"),
             ))
    ).group_by(models.Wristband.recipient_name).having(func.count(models.Wristband.id) >= 2
    ).order_by(func.count(models.Wristband.id).desc()).limit(10).all()
    high_frequency_missing = [schemas.HighFrequencyMissingItem(
        person_name=r[0], count=r[1], serial_numbers=(r[2] or "").split(",")[:10]
    ) for r in hf_rows]

    lag_rows = db.query(models.Wristband).filter(
        _overdue_filter(today)
    ).order_by(models.Wristband.expected_return_date.asc()).limit(20).all()
    recovery_lag = [schemas.RecoveryLagItem(
        serial_number=w.serial_number,
        recipient_name=w.recipient_name,
        expected_return_date=w.expected_return_date,
        days_overdue=(today - w.expected_return_date).days if w.expected_return_date else 0
    ) for w in lag_rows]

    inc_rows = db.query(models.AbnormalRecord).options(
        joinedload(models.AbnormalRecord.wristband)
    ).filter(models.AbnormalRecord.handled == False
    ).order_by(models.AbnormalRecord.reported_at.asc()).limit(20).all()
    incomplete_abnormal = []
    for r in inc_rows:
        wb = r.wristband
        hours = (datetime.utcnow() - r.reported_at).total_seconds() / 3600
        incomplete_abnormal.append(schemas.IncompleteAbnormalItem(
            abnormal_record_id=r.id,
            serial_number=wb.serial_number if wb else "",
            abnormal_type=r.abnormal_type,
            reported_at=r.reported_at,
            hours_pending=round(hours, 1)
        ))

    overdue_by_batch = []
    batch_rows = db.query(
        models.Batch.id,
        models.Batch.batch_code,
        models.Batch.name,
        func.count(models.Wristband.id).filter(models.Wristband.status == "已发放"),
        func.count(models.Wristband.id).filter(
            _overdue_filter(today)
        )
    ).outerjoin(models.Wristband, models.Batch.id == models.Wristband.batch_id
    ).group_by(models.Batch.id).all()
    for b in batch_rows:
        total_issued = b[3] or 0
        overdue_cnt = b[4] or 0
        if overdue_cnt > 0:
            overdue_by_batch.append(schemas.OverdueByBatchItem(
                batch_id=b[0],
                batch_code=b[1],
                batch_name=b[2],
                total_issued=total_issued,
                overdue_count=overdue_cnt,
                overdue_rate=round(overdue_cnt / total_issued * 100, 2) if total_issued > 0 else 0
            ))
    overdue_by_batch.sort(key=lambda x: x.overdue_count, reverse=True)

    overdue_by_person = []
    person_rows = db.query(
        models.ResponsiblePerson.id,
        models.ResponsiblePerson.name,
        models.ResponsiblePerson.department,
        func.count(models.Wristband.id).filter(models.Wristband.status == "已发放"),
        func.count(models.Wristband.id).filter(
            _overdue_filter(today)
        )
    ).outerjoin(models.Wristband, models.ResponsiblePerson.id == models.Wristband.responsible_person_id
    ).group_by(models.ResponsiblePerson.id).all()
    for p in person_rows:
        total_issued = p[3] or 0
        overdue_cnt = p[4] or 0
        if overdue_cnt > 0:
            overdue_by_person.append(schemas.OverdueByPersonItem(
                person_id=p[0],
                person_name=p[1],
                department=p[2],
                total_issued=total_issued,
                overdue_count=overdue_cnt,
                overdue_rate=round(overdue_cnt / total_issued * 100, 2) if total_issued > 0 else 0
            ))
    overdue_by_person.sort(key=lambda x: x.overdue_count, reverse=True)

    return schemas.StatisticsResponse(
        total_batches=total_batches,
        total_wristbands=total_wb,
        pending_issue=status_counts.get("待发放", 0),
        issued=status_counts.get("已发放", 0),
        pending_return_confirm=pending_return_confirm,
        returned=status_counts.get("已回收", 0),
        abnormal_observation=status_counts.get("异常观察", 0),
        disabled=status_counts.get("停用", 0),
        overdue_count=overdue_return,
        color_distribution=color_distribution,
        recovery_timely_rate=recovery_timely_rate,
        recovery_rate_trend=recovery_trend,
        responsible_load=responsible_load,
        pending_items=pending_items,
        high_frequency_missing=high_frequency_missing,
        recovery_lag=recovery_lag,
        incomplete_abnormal=incomplete_abnormal,
        overdue_by_batch=overdue_by_batch,
        overdue_by_person=overdue_by_person
    )


@app.get("/api/transfers")
def list_transfers(
    status: Optional[str] = None,
    serial_number: Optional[str] = None,
    from_cabinet_id: Optional[int] = None,
    to_cabinet_id: Optional[int] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    _=Depends(auth.get_current_user)
):
    query = db.query(models.WristbandTransfer)

    if status:
        query = query.filter(models.WristbandTransfer.status == status)
    if serial_number:
        query = query.filter(models.WristbandTransfer.serial_number.contains(serial_number))
    if from_cabinet_id:
        query = query.filter(models.WristbandTransfer.from_cabinet_id == from_cabinet_id)
    if to_cabinet_id:
        query = query.filter(models.WristbandTransfer.to_cabinet_id == to_cabinet_id)
    if date_from:
        query = query.filter(models.WristbandTransfer.created_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.filter(models.WristbandTransfer.created_at <= datetime.combine(date_to, datetime.max.time()))

    total = query.count()
    items = query.order_by(models.WristbandTransfer.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()

    result = []
    for t in items:
        resp = schemas.TransferResponse.model_validate(t)
        if t.from_cabinet:
            resp.from_cabinet_code = t.from_cabinet.code
        if t.from_responsible_person:
            resp.from_responsible_person_name = t.from_responsible_person.name
        if t.to_cabinet:
            resp.to_cabinet_code = t.to_cabinet.code
        if t.to_responsible_person:
            resp.to_responsible_person_name = t.to_responsible_person.name
        if t.wristband:
            resp.color = t.wristband.color
            if t.wristband.batch:
                resp.batch_code = t.wristband.batch.batch_code
        result.append(resp)

    return {"total": total, "page": page, "page_size": page_size, "items": result}


@app.post("/api/transfers")
def create_transfer(
    data: schemas.TransferCreateRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    if not data.wristband_ids:
        raise HTTPException(status_code=400, detail="请选择要流转的凭证")
    if not data.to_cabinet_id:
        raise HTTPException(status_code=400, detail="请选择目标柜位")
    if not data.to_responsible_person_id:
        raise HTTPException(status_code=400, detail="请选择目标负责人")

    target_cabinet = db.query(models.Cabinet).filter(models.Cabinet.id == data.to_cabinet_id).first()
    if not target_cabinet:
        raise HTTPException(status_code=404, detail="目标柜位不存在")
    target_person = db.query(models.ResponsiblePerson).filter(models.ResponsiblePerson.id == data.to_responsible_person_id).first()
    if not target_person:
        raise HTTPException(status_code=404, detail="目标负责人不存在")

    now = datetime.utcnow()
    date_str = now.strftime("%Y%m%d")
    prefix = f"TR-{date_str}-"
    last_transfer = db.query(models.WristbandTransfer).filter(
        models.WristbandTransfer.transfer_code.like(f"{prefix}%")
    ).order_by(models.WristbandTransfer.id.desc()).first()
    seq = 1
    if last_transfer:
        try:
            seq = int(last_transfer.transfer_code.split("-")[-1]) + 1
        except (ValueError, IndexError):
            seq = 1

    created_count = 0
    skipped_pending = 0
    skipped_same = 0
    for wb_id in data.wristband_ids:
        wb = db.query(models.Wristband).filter(models.Wristband.id == wb_id).first()
        if not wb:
            continue
        if wb.status != "待发放":
            continue
        if wb.cabinet_id == data.to_cabinet_id and wb.responsible_person_id == data.to_responsible_person_id:
            skipped_same += 1
            continue

        pending = db.query(models.WristbandTransfer).filter(
            models.WristbandTransfer.wristband_id == wb.id,
            models.WristbandTransfer.status == "待确认"
        ).first()
        if pending:
            skipped_pending += 1
            continue

        transfer_code = f"{prefix}{seq:04d}"
        seq += 1

        transfer = models.WristbandTransfer(
            transfer_code=transfer_code,
            wristband_id=wb.id,
            serial_number=wb.serial_number,
            from_cabinet_id=wb.cabinet_id,
            from_responsible_person_id=wb.responsible_person_id,
            to_cabinet_id=data.to_cabinet_id,
            to_responsible_person_id=data.to_responsible_person_id,
            transfer_reason=data.transfer_reason,
            remark=data.remark,
            status="待确认",
            creator_id=current_user.id,
            creator_name=current_user.full_name or current_user.username,
            created_at=now
        )
        db.add(transfer)
        created_count += 1

    db.commit()
    msg_parts = [f"已创建 {created_count} 条点位流转记录"]
    if skipped_pending:
        msg_parts.append(f"{skipped_pending} 条已有待审批流转单已跳过")
    if skipped_same:
        msg_parts.append(f"{skipped_same} 条目标与当前相同已跳过")
    return {"message": "，".join(msg_parts), "created": created_count, "skipped_pending": skipped_pending, "skipped_same": skipped_same}


@app.post("/api/transfers/{transfer_id}/confirm")
def confirm_transfer(
    transfer_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    transfer = db.query(models.WristbandTransfer).filter(models.WristbandTransfer.id == transfer_id).first()
    if not transfer:
        raise HTTPException(status_code=404, detail="流转记录不存在")
    if transfer.status == "已确认":
        raise HTTPException(status_code=400, detail="该流转记录已生效")
    if transfer.status == "已取消":
        raise HTTPException(status_code=400, detail="该流转记录已作废")

    wb = db.query(models.Wristband).filter(models.Wristband.id == transfer.wristband_id).first()
    if not wb:
        raise HTTPException(status_code=404, detail="关联手环不存在")
    if wb.status != "待发放":
        raise HTTPException(status_code=400, detail=f"凭证当前状态为「{wb.status}」，无法执行点位流转")

    if wb.cabinet_id != transfer.from_cabinet_id or wb.responsible_person_id != transfer.from_responsible_person_id:
        raise HTTPException(status_code=400, detail="凭证当前点位或责任人与流转单记录不一致，可能已被其他流转更新，请刷新后重试")

    now = datetime.utcnow()

    other_pending = db.query(models.WristbandTransfer).filter(
        models.WristbandTransfer.wristband_id == transfer.wristband_id,
        models.WristbandTransfer.status == "待确认",
        models.WristbandTransfer.id != transfer_id
    ).all()
    canceled_count = 0
    for ot in other_pending:
        ot.status = "已取消"
        ot.confirmer_id = current_user.id
        ot.confirmer_name = current_user.full_name or current_user.username
        ot.confirmed_at = now
        if ot.remark:
            ot.remark = f"{ot.remark}\n[系统作废：另一流转单已生效]"
        else:
            ot.remark = "[系统作废：另一流转单已生效]"
        canceled_count += 1

    transfer.status = "已确认"
    transfer.confirmer_id = current_user.id
    transfer.confirmer_name = current_user.full_name or current_user.username
    transfer.confirmed_at = now

    wb.cabinet_id = transfer.to_cabinet_id
    wb.responsible_person_id = transfer.to_responsible_person_id

    db.commit()
    msg = "点位流转生效"
    if canceled_count:
        msg += f"，同时作废了该凭证的其他 {canceled_count} 条待审批流转单"
    return {"message": msg, "status": transfer.status, "canceled_others": canceled_count}


@app.post("/api/transfers/{transfer_id}/cancel")
def cancel_transfer(
    transfer_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user)
):
    transfer = db.query(models.WristbandTransfer).filter(models.WristbandTransfer.id == transfer_id).first()
    if not transfer:
        raise HTTPException(status_code=404, detail="流转记录不存在")
    if transfer.status != "待确认":
        raise HTTPException(status_code=400, detail=f"当前状态为「{transfer.status}」，无法取消")

    transfer.status = "已取消"
    transfer.confirmer_id = current_user.id
    transfer.confirmer_name = current_user.full_name or current_user.username
    transfer.confirmed_at = datetime.utcnow()

    db.commit()
    return {"message": "流转申请已作废", "status": transfer.status}


@app.get("/api/wristbands/{serial}/timeline", response_model=schemas.WristbandTimelineResponse)
def get_wristband_timeline(serial: str, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    wb = db.query(models.Wristband).filter(models.Wristband.serial_number == serial).first()
    if not wb:
        raise HTTPException(status_code=404, detail="手环不存在")

    resp = schemas.WristbandResponse.model_validate(wb)
    if wb.batch:
        resp.batch_code = wb.batch.batch_code
        resp.batch_name = wb.batch.name
    if wb.cabinet:
        resp.cabinet_code = wb.cabinet.code
    if wb.responsible_person:
        resp.responsible_person_name = wb.responsible_person.name
    today = date.today()
    is_overdue = _is_overdue(wb, today)
    resp.is_overdue = is_overdue
    resp.days_overdue = (today - wb.expected_return_date).days if is_overdue and wb.expected_return_date else 0

    timeline = []

    def _cabinet_name(rec):
        cab = getattr(rec, "cabinet", None)
        if cab is not None:
            return cab.code
        return wb.cabinet.code if wb.cabinet else None

    def _person_name(rec):
        person = getattr(rec, "responsible_person", None)
        if person is not None:
            return person.name
        return wb.responsible_person.name if wb.responsible_person else None

    timeline.append(schemas.TimelineEvent(
        event_type="导入",
        event_time=wb.created_at,
        operator_name="系统导入",
        cabinet_info=(wb.initial_cabinet.code if wb.initial_cabinet else None) or (wb.cabinet.code if wb.cabinet else None),
        responsible_person=(wb.initial_responsible_person.name if wb.initial_responsible_person else None) or (wb.responsible_person.name if wb.responsible_person else None),
        remark=f"批次：{wb.batch.batch_code if wb.batch else '-'}"
    ))

    for issue in wb.issue_records:
        timeline.append(schemas.TimelineEvent(
            event_type="发放",
            event_time=issue.issued_at,
            operator_name=issue.issue_person_name,
            recipient_name=issue.recipient_name,
            recipient_phone=issue.recipient_phone,
            cabinet_info=_cabinet_name(issue),
            responsible_person=_person_name(issue),
            remark=issue.remark,
            extra_info={
                "issue_location": issue.issue_location,
                "expected_return_date": str(issue.expected_return_date) if issue.expected_return_date else None
            }
        ))

    for ret in wb.return_records:
        timeline.append(schemas.TimelineEvent(
            event_type="归还提交",
            event_time=ret.returned_at,
            operator_name=ret.return_person_name,
            cabinet_info=_cabinet_name(ret),
            responsible_person=_person_name(ret),
            remark=f"状况：{ret.condition}；{ret.remark or ''}".strip("；"),
            extra_info={
                "return_location": ret.return_location,
                "condition": ret.condition
            }
        ))
        if ret.confirmed and ret.confirmed_at:
            timeline.append(schemas.TimelineEvent(
                event_type="归还确认",
                event_time=ret.confirmed_at,
                operator_name=ret.confirmed_by,
                cabinet_info=_cabinet_name(ret),
                responsible_person=_person_name(ret),
                remark=ret.remark
            ))

    for abnormal in wb.abnormal_records:
        timeline.append(schemas.TimelineEvent(
            event_type="异常上报",
            event_time=abnormal.reported_at,
            operator_name=abnormal.reporter_name,
            cabinet_info=_cabinet_name(abnormal),
            responsible_person=_person_name(abnormal),
            remark=f"类型：{abnormal.abnormal_type}；{abnormal.description or ''}".strip("；"),
            extra_info={
                "abnormal_type": abnormal.abnormal_type,
                "description": abnormal.description,
                "missing_explanation": abnormal.missing_explanation
            }
        ))
        if abnormal.handled and abnormal.handled_at:
            timeline.append(schemas.TimelineEvent(
                event_type="异常处理",
                event_time=abnormal.handled_at,
                operator_name=abnormal.handler_name,
                cabinet_info=_cabinet_name(abnormal),
                responsible_person=_person_name(abnormal),
                remark=abnormal.handling_result
            ))

    for transfer in wb.transfer_records:
        timeline.append(schemas.TimelineEvent(
            event_type="调拨创建",
            event_time=transfer.created_at,
            operator_name=transfer.creator_name,
            cabinet_info=f"{transfer.from_cabinet.code if transfer.from_cabinet else '-'} → {transfer.to_cabinet.code if transfer.to_cabinet else '-'}",
            responsible_person=f"{transfer.from_responsible_person.name if transfer.from_responsible_person else '-'} → {transfer.to_responsible_person.name if transfer.to_responsible_person else '-'}",
            remark=transfer.transfer_reason or transfer.remark or "",
            extra_info={
                "transfer_code": transfer.transfer_code,
                "status": transfer.status
            }
        ))
        if transfer.status in ["已确认", "已取消"] and transfer.confirmed_at:
            event_type = "调拨确认" if transfer.status == "已确认" else "调拨取消"
            timeline.append(schemas.TimelineEvent(
                event_type=event_type,
                event_time=transfer.confirmed_at,
                operator_name=transfer.confirmer_name,
                cabinet_info=transfer.to_cabinet.code if transfer.to_cabinet else None,
                responsible_person=transfer.to_responsible_person.name if transfer.to_responsible_person else None,
                remark=transfer.remark
            ))

    timeline.sort(key=lambda e: e.event_time)

    return schemas.WristbandTimelineResponse(
        wristband=resp,
        timeline=timeline
    )
