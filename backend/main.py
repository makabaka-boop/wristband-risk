from fastapi import FastAPI, Depends, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import func, or_, and_, case, text
from datetime import datetime, date, timedelta
from typing import Optional, List
import models, schemas, auth
from database import engine, get_db, Base

Base.metadata.create_all(bind=engine)

MAX_IMPORT_COUNT = 2000

app = FastAPI(title="高敏区域电子腕带闭环追踪平台 API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _run_migrations(db: Session):
    migrations = [
        "ALTER TABLE issue_records ADD COLUMN cabinet_snapshot VARCHAR(50)",
        "ALTER TABLE issue_records ADD COLUMN responsible_person_snapshot VARCHAR(100)",
        "ALTER TABLE return_records ADD COLUMN cabinet_snapshot VARCHAR(50)",
        "ALTER TABLE return_records ADD COLUMN responsible_person_snapshot VARCHAR(100)",
        "ALTER TABLE abnormal_records ADD COLUMN cabinet_snapshot VARCHAR(50)",
        "ALTER TABLE abnormal_records ADD COLUMN responsible_person_snapshot VARCHAR(100)",
    ]
    for sql in migrations:
        try:
            db.execute(text(sql))
            db.commit()
        except Exception:
            db.rollback()


@app.on_event("startup")
def startup_event():
    db = next(get_db())
    _run_migrations(db)
    auth.init_default_user(db)
    _init_basic_data(db)
    db.close()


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


def _coerce_int_id(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _validate_references(db: Session, color_rule_id=None, cabinet_id=None, responsible_person_id=None):
    if color_rule_id is not None:
        cid = _coerce_int_id(color_rule_id)
        if cid is not None and not db.query(models.ColorRule).filter(models.ColorRule.id == cid).first():
            raise HTTPException(status_code=400, detail=f"颜色规则不存在(ID={color_rule_id})")
    if cabinet_id is not None:
        cid = _coerce_int_id(cabinet_id)
        if cid is not None and not db.query(models.Cabinet).filter(models.Cabinet.id == cid).first():
            raise HTTPException(status_code=400, detail=f"柜位不存在(ID={cabinet_id})")
    if responsible_person_id is not None:
        rid = _coerce_int_id(responsible_person_id)
        if rid is not None and not db.query(models.ResponsiblePerson).filter(models.ResponsiblePerson.id == rid).first():
            raise HTTPException(status_code=400, detail=f"责任人不存在(ID={responsible_person_id})")


def _has_unhandled_abnormals(db: Session, wristband_id: int, exclude_record_id: int = None):
    q = db.query(models.AbnormalRecord).filter(
        models.AbnormalRecord.wristband_id == wristband_id,
        models.AbnormalRecord.handled == False
    )
    if exclude_record_id:
        q = q.filter(models.AbnormalRecord.id != exclude_record_id)
    return q.count() > 0


def _is_currently_held(wb: models.Wristband) -> bool:
    """凭证是否仍被持有人实际持有（已授权出场但尚未完成归还）。
    用于阻止风险处置直接把仍在外的凭证改回可发放/已回收状态而绕过归还闭环。"""
    return wb.issued_at is not None and wb.returned_at is None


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
        resp = schemas.BatchResponse.model_validate(b)
        actual_count = db.query(func.count(models.Wristband.id)).filter(models.Wristband.batch_id == b.id).scalar()
        resp.wristband_count = actual_count
        b.total_quantity = actual_count
        result.append(resp)
    db.commit()
    return result


@app.post("/api/batches", response_model=schemas.BatchResponse)
def create_batch(data: schemas.BatchCreate, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    if db.query(models.Batch).filter(models.Batch.batch_code == data.batch_code).first():
        raise HTTPException(status_code=400, detail="批次编号已存在")

    color_rule_id = _coerce_int_id(data.color_rule_id)
    cabinet_id = _coerce_int_id(data.cabinet_id)
    responsible_person_id = _coerce_int_id(data.responsible_person_id)
    _validate_references(db, color_rule_id=color_rule_id, cabinet_id=cabinet_id, responsible_person_id=responsible_person_id)

    b = models.Batch(
        batch_code=data.batch_code,
        name=data.name,
        color_rule_id=color_rule_id,
        cabinet_id=cabinet_id,
        responsible_person_id=responsible_person_id,
        total_quantity=0,
        event_date=data.event_date,
        description=data.description,
        status=data.status,
    )
    db.add(b)
    db.commit()
    db.refresh(b)
    return b


@app.get("/api/batches/{batch_id}", response_model=schemas.BatchResponse)
def get_batch(batch_id: int, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    b = db.query(models.Batch).filter(models.Batch.id == batch_id).first()
    if not b:
        raise HTTPException(status_code=404, detail="批次不存在")
    resp = schemas.BatchResponse.model_validate(b)
    actual_count = db.query(func.count(models.Wristband.id)).filter(models.Wristband.batch_id == b.id).scalar()
    resp.wristband_count = actual_count
    b.total_quantity = actual_count
    db.commit()
    return resp


@app.put("/api/batches/{batch_id}", response_model=schemas.BatchResponse)
def update_batch(batch_id: int, data: schemas.BatchUpdate, db: Session = Depends(get_db), _=Depends(auth.get_current_user)):
    b = db.query(models.Batch).filter(models.Batch.id == batch_id).first()
    if not b:
        raise HTTPException(status_code=404, detail="批次不存在")

    update_data = data.model_dump(exclude_unset=True)
    coerced = {}
    for k, v in update_data.items():
        if k in ("color_rule_id", "cabinet_id", "responsible_person_id"):
            coerced[k] = _coerce_int_id(v)
        else:
            coerced[k] = v

    _validate_references(
        db,
        color_rule_id=coerced.get("color_rule_id", b.color_rule_id),
        cabinet_id=coerced.get("cabinet_id", b.cabinet_id),
        responsible_person_id=coerced.get("responsible_person_id", b.responsible_person_id),
    )

    for k, v in coerced.items():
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

    cabinet_id = _coerce_int_id(data.cabinet_id) or batch.cabinet_id
    responsible_person_id = _coerce_int_id(data.responsible_person_id) or batch.responsible_person_id
    _validate_references(db, cabinet_id=cabinet_id, responsible_person_id=responsible_person_id)

    if batch.color_rule_id:
        color_rule = db.query(models.ColorRule).filter(models.ColorRule.id == batch.color_rule_id).first()
        if color_rule and color_rule.color != data.color:
            raise HTTPException(status_code=400, detail=f"颜色规则不匹配：批次指定颜色为「{color_rule.color}」，当前导入颜色为「{data.color}」")

    start_num = _extract_number(data.start_serial)
    prefix = _extract_prefix(data.start_serial)

    count = data.count
    if data.end_serial:
        end_num = _extract_number(data.end_serial)
        end_prefix = _extract_prefix(data.end_serial)
        if start_num is None or end_num is None:
            raise HTTPException(status_code=400, detail="起始编号和结束编号必须包含数字部分")
        if end_prefix != prefix:
            raise HTTPException(status_code=400, detail="起始编号和结束编号前缀必须一致")
        if end_num < start_num:
            raise HTTPException(status_code=400, detail="结束编号必须大于或等于起始编号")
        count = end_num - start_num + 1
    elif count is None:
        count = 1

    if count <= 0:
        raise HTTPException(status_code=400, detail="导入数量必须大于0")
    if count > MAX_IMPORT_COUNT:
        raise HTTPException(status_code=400, detail=f"单次导入数量不能超过{MAX_IMPORT_COUNT}个，当前请求{count}个")

    imported = 0
    for i in range(count):
        serial = f"{prefix}{start_num + i:06d}" if start_num is not None else f"{data.start_serial}-{i+1:04d}"
        if db.query(models.Wristband).filter(models.Wristband.serial_number == serial).first():
            continue
        wb = models.Wristband(
            serial_number=serial,
            batch_id=data.batch_id,
            color=data.color,
            cabinet_id=cabinet_id,
            responsible_person_id=responsible_person_id,
            expected_return_date=data.expected_return_date,
            status="待发放"
        )
        db.add(wb)
        imported += 1

    actual_count = db.query(func.count(models.Wristband.id)).filter(models.Wristband.batch_id == data.batch_id).scalar()
    batch.total_quantity = actual_count + imported
    db.commit()
    batch.total_quantity = db.query(func.count(models.Wristband.id)).filter(models.Wristband.batch_id == data.batch_id).scalar()
    db.commit()
    return {"imported": imported, "batch_total": batch.total_quantity}


def _extract_number(s: str):
    num_str = "".join([c for c in s if c.isdigit()])
    return int(num_str) if num_str else None


def _extract_prefix(s: str):
    return "".join([c for c in s if not c.isdigit()]) or "WB"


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
    wb.remark = data.remark

    cabinet_snapshot = wb.cabinet.code if wb.cabinet else None
    person_snapshot = wb.responsible_person.name if wb.responsible_person else None

    record = models.IssueRecord(
        wristband_id=wb.id,
        recipient_name=data.recipient_name,
        recipient_phone=data.recipient_phone,
        recipient_id_card=data.recipient_id_card,
        issue_person_id=current_user.id,
        issue_person_name=current_user.full_name or current_user.username,
        issue_location=data.issue_location,
        expected_return_date=data.expected_return_date,
        remark=data.remark,
        issued_at=now,
        cabinet_snapshot=cabinet_snapshot,
        responsible_person_snapshot=person_snapshot,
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

    now = datetime.utcnow()
    wb.status = "待回收确认"

    cabinet_snapshot = wb.cabinet.code if wb.cabinet else None
    person_snapshot = wb.responsible_person.name if wb.responsible_person else None

    record = models.ReturnRecord(
        wristband_id=wb.id,
        return_person_id=current_user.id,
        return_person_name=current_user.full_name or current_user.username,
        return_location=data.return_location,
        condition=data.condition,
        remark=data.remark,
        returned_at=now,
        confirmed=False,
        cabinet_snapshot=cabinet_snapshot,
        responsible_person_snapshot=person_snapshot,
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

    cabinet_snapshot = wb.cabinet.code if wb.cabinet else None
    person_snapshot = wb.responsible_person.name if wb.responsible_person else None

    if record.condition == "损坏" or record.condition == "遗失":
        wb.status = "异常观察"
        wb.abnormal_flag = True
        wb.abnormal_type = f"回收{record.condition}"
        wb.returned_at = now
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
            reported_at=now,
            handled=False,
            cabinet_snapshot=cabinet_snapshot,
            responsible_person_snapshot=person_snapshot,
        )
        db.add(abnormal_record)
    else:
        wb.status = "已回收"
        wb.returned_at = now
        if not _has_unhandled_abnormals(db, wb.id):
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

    cabinet_snapshot = wb.cabinet.code if wb.cabinet else None
    person_snapshot = wb.responsible_person.name if wb.responsible_person else None

    record = models.AbnormalRecord(
        wristband_id=wb.id,
        abnormal_type=data.abnormal_type,
        description=data.description,
        missing_explanation=data.missing_explanation,
        reporter_id=current_user.id,
        reporter_name=current_user.full_name or current_user.username,
        reported_at=now,
        handled=False,
        cabinet_snapshot=cabinet_snapshot,
        responsible_person_snapshot=person_snapshot,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return {"message": "异常已记录", "abnormal_record_id": record.id, "status": wb.status}


ALLOWED_ABNORMAL_STATUS_TRANSITIONS = {"待发放", "已回收", "停用", "异常观察"}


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

    if data.change_status_to:
        if data.change_status_to not in ALLOWED_ABNORMAL_STATUS_TRANSITIONS:
            raise HTTPException(
                status_code=400,
                detail=f"风险处置后仅允许设置为：{'、'.join(sorted(ALLOWED_ABNORMAL_STATUS_TRANSITIONS))}，不能直接设为「{data.change_status_to}」以绕过正常流程"
            )
        # 凭证仍在外（已发放未归还）时，不允许直接改回「待发放/已回收」绕过归还闭环，
        # 只能保持观察或停用；需先走正常离场归还流程
        if data.change_status_to in {"待发放", "已回收"} and _is_currently_held(wb):
            raise HTTPException(
                status_code=400,
                detail=f"该凭证仍处于「已发放」在外状态，风险处置不能直接改为「{data.change_status_to}」，请先完成离场归还复核，或改为「停用/异常观察」"
            )
        wb.status = data.change_status_to
        if data.change_status_to != "异常观察":
            if not _has_unhandled_abnormals(db, wb.id, exclude_record_id=record.id):
                wb.abnormal_flag = False
                wb.abnormal_type = None
    else:
        if not _has_unhandled_abnormals(db, wb.id, exclude_record_id=record.id):
            wb.abnormal_flag = False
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
    query = db.query(models.IssueRecord).join(models.Wristband, models.IssueRecord.wristband_id == models.Wristband.id)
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
        wb = db.query(models.Wristband).filter(models.Wristband.id == r.wristband_id).first()
        if wb:
            resp.serial_number = wb.serial_number
        result.append(resp)
    return result


@app.get("/api/return-records", response_model=List[schemas.ReturnRecordResponse])
def list_return_records(
    confirmed: Optional[bool] = None,
    db: Session = Depends(get_db),
    _=Depends(auth.get_current_user)
):
    query = db.query(models.ReturnRecord)
    if confirmed is not None:
        query = query.filter(models.ReturnRecord.confirmed == confirmed)
    records = query.order_by(models.ReturnRecord.returned_at.desc()).limit(200).all()

    wb_ids = [r.wristband_id for r in records]
    wb_map = {}
    if wb_ids:
        wbs = db.query(models.Wristband).filter(models.Wristband.id.in_(wb_ids)).all()
        wb_map = {wb.id: wb for wb in wbs}

    today = date.today()
    result = []
    for r in records:
        resp = schemas.ReturnRecordResponse.model_validate(r)
        wb = wb_map.get(r.wristband_id)
        if wb:
            resp.serial_number = wb.serial_number
            is_overdue = _is_overdue(wb, today)
            resp.is_overdue = is_overdue
            resp.days_overdue = (today - wb.expected_return_date).days if is_overdue and wb.expected_return_date else 0
        result.append(resp)
    return result


@app.get("/api/abnormal-records", response_model=List[schemas.AbnormalRecordResponse])
def list_abnormal_records(
    handled: Optional[bool] = None,
    overdue_only: Optional[bool] = None,
    db: Session = Depends(get_db),
    _=Depends(auth.get_current_user)
):
    query = db.query(models.AbnormalRecord)
    if handled is not None:
        query = query.filter(models.AbnormalRecord.handled == handled)
    if overdue_only:
        today = date.today()
        overdue_wb_ids = db.query(models.Wristband.id).filter(_overdue_filter(today)).subquery()
        query = query.filter(models.AbnormalRecord.wristband_id.in_(overdue_wb_ids))
    records = query.order_by(models.AbnormalRecord.reported_at.desc()).limit(200).all()

    wb_ids = [r.wristband_id for r in records]
    wb_map = {}
    if wb_ids:
        wbs = db.query(models.Wristband).filter(models.Wristband.id.in_(wb_ids)).all()
        wb_map = {wb.id: wb for wb in wbs}

    today = date.today()
    result = []
    for r in records:
        resp = schemas.AbnormalRecordResponse.model_validate(r)
        wb = wb_map.get(r.wristband_id)
        if wb:
            resp.serial_number = wb.serial_number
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

    all_confirmed_returns = db.query(models.ReturnRecord).filter(
        models.ReturnRecord.confirmed == True
    ).order_by(models.ReturnRecord.returned_at).all()
    all_issues = db.query(models.IssueRecord).order_by(models.IssueRecord.issued_at).all()

    issues_by_wristband = {}
    for ir in all_issues:
        issues_by_wristband.setdefault(ir.wristband_id, []).append(ir)

    def _match_issue_to_return(ret_record):
        candidates = issues_by_wristband.get(ret_record.wristband_id, [])
        best = None
        for ir in candidates:
            if ir.issued_at <= ret_record.returned_at:
                if best is None or ir.issued_at > best.issued_at:
                    best = ir
        return best

    period_start = datetime.combine(today - timedelta(days=6), datetime.min.time())
    period_end = datetime.combine(today, datetime.max.time())

    returned_timely = 0
    total_returned_confirmed_in_period = 0
    recovery_trend = []
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        day_start = datetime.combine(d, datetime.min.time())
        day_end = datetime.combine(d, datetime.max.time())
        day_issued = db.query(func.count(models.IssueRecord.id)).filter(
            and_(models.IssueRecord.issued_at >= day_start, models.IssueRecord.issued_at <= day_end)
        ).scalar() or 0
        day_returned_confirmed = db.query(func.count(models.ReturnRecord.id)).filter(
            and_(
                models.ReturnRecord.confirmed == True,
                models.ReturnRecord.confirmed_at >= day_start,
                models.ReturnRecord.confirmed_at <= day_end
            )
        ).scalar() or 0

        timely = 0
        day_returns = [r for r in all_confirmed_returns if r.confirmed_at and day_start <= r.confirmed_at <= day_end]
        for ret in day_returns:
            matched_issue = _match_issue_to_return(ret)
            if matched_issue and matched_issue.expected_return_date:
                if ret.returned_at.date() <= matched_issue.expected_return_date:
                    timely += 1

        returned_timely += timely
        total_returned_confirmed_in_period += day_returned_confirmed
        recovery_trend.append(schemas.RecoveryRateItem(
            date=str(d),
            issued_count=day_issued,
            returned_count=day_returned_confirmed,
            timely_count=timely,
            timely_rate=round(timely / day_returned_confirmed * 100, 2) if day_returned_confirmed > 0 else 0
        ))
    recovery_timely_rate = round(returned_timely / total_returned_confirmed_in_period * 100, 2) if total_returned_confirmed_in_period > 0 else 0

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

    inc_rows = db.query(models.AbnormalRecord).filter(models.AbnormalRecord.handled == False
    ).order_by(models.AbnormalRecord.reported_at.asc()).limit(20).all()
    incomplete_abnormal = []
    wb_ids_inc = list(set(r.wristband_id for r in inc_rows))
    wb_map_inc = {}
    if wb_ids_inc:
        wbs_inc = db.query(models.Wristband).filter(models.Wristband.id.in_(wb_ids_inc)).all()
        wb_map_inc = {wb.id: wb for wb in wbs_inc}
    for r in inc_rows:
        wb = wb_map_inc.get(r.wristband_id)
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

    init_cabinet = None
    init_person = None
    first_issue = min((ir.issued_at for ir in wb.issue_records), default=None)
    first_transfer_create = min((t.created_at for t in wb.transfer_records), default=None)
    if not first_issue and not first_transfer_create:
        init_cabinet = wb.cabinet.code if wb.cabinet else None
        init_person = wb.responsible_person.name if wb.responsible_person else None
    else:
        earliest = min(x for x in [first_issue, first_transfer_create] if x is not None)
        transfers_before = [t for t in wb.transfer_records if t.created_at <= earliest and t.status == "已确认"]
        if transfers_before:
            last_t = max(transfers_before, key=lambda t: t.confirmed_at)
            init_cabinet = last_t.to_cabinet.code if last_t.to_cabinet else None
            init_person = last_t.to_responsible_person.name if last_t.to_responsible_person else None
        else:
            init_cabinet = wb.cabinet.code if wb.cabinet else None
            init_person = wb.responsible_person.name if wb.responsible_person else None

    timeline.append(schemas.TimelineEvent(
        event_type="导入",
        event_time=wb.created_at,
        operator_name="系统导入",
        cabinet_info=init_cabinet,
        responsible_person=init_person,
        remark=f"批次：{wb.batch.batch_code if wb.batch else '-'}"
    ))

    for issue in wb.issue_records:
        cabinet_info = issue.cabinet_snapshot or (wb.cabinet.code if wb.cabinet else None)
        person_info = issue.responsible_person_snapshot or (wb.responsible_person.name if wb.responsible_person else None)
        timeline.append(schemas.TimelineEvent(
            event_type="发放",
            event_time=issue.issued_at,
            operator_name=issue.issue_person_name,
            recipient_name=issue.recipient_name,
            recipient_phone=issue.recipient_phone,
            cabinet_info=cabinet_info,
            responsible_person=person_info,
            remark=issue.remark,
            extra_info={
                "issue_location": issue.issue_location,
                "expected_return_date": str(issue.expected_return_date) if issue.expected_return_date else None
            }
        ))

    for ret in wb.return_records:
        cabinet_info = ret.cabinet_snapshot or (wb.cabinet.code if wb.cabinet else None)
        person_info = ret.responsible_person_snapshot or (wb.responsible_person.name if wb.responsible_person else None)
        timeline.append(schemas.TimelineEvent(
            event_type="归还提交",
            event_time=ret.returned_at,
            operator_name=ret.return_person_name,
            cabinet_info=cabinet_info,
            responsible_person=person_info,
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
                cabinet_info=cabinet_info,
                responsible_person=person_info,
                remark=ret.remark
            ))

    for abnormal in wb.abnormal_records:
        cabinet_info = abnormal.cabinet_snapshot or (wb.cabinet.code if wb.cabinet else None)
        person_info = abnormal.responsible_person_snapshot or (wb.responsible_person.name if wb.responsible_person else None)
        timeline.append(schemas.TimelineEvent(
            event_type="异常上报",
            event_time=abnormal.reported_at,
            operator_name=abnormal.reporter_name,
            cabinet_info=cabinet_info,
            responsible_person=person_info,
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
                cabinet_info=cabinet_info,
                responsible_person=person_info,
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
