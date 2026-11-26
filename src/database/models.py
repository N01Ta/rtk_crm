# --- START OF FILE models.py ---
import asyncio
import time
import logging
from sqlalchemy import (Boolean, Column, ForeignKey, Integer, String, JSON, Date, Float,
                        Text, DateTime, Enum as SQLAlchemyEnum, UniqueConstraint, Index, Table, and_,
                        Computed,select, insert)
# --- Import JSONB and TSVectorType specifically for PostgreSQL ---
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
# --- Import Session for type hinting in the helper function ---
from sqlalchemy.orm import relationship, backref, joinedload, selectinload, Session
from sqlalchemy.sql import func, desc
from database import *  # Assuming database.py defines Base and engine
import enum  # Стандартный enum Python
from datetime import datetime


# --- Enums ---

class ProgramCategoryEnum(str, enum.Enum):
    INTERN = "intern"
    AGENT = "agent"


class TrainingTaskStatusEnum(str, enum.Enum):
    PENDING = "pending"
    COMPLETED = "completed"
    CONFIRMED = "confirmed"


class CancelStatus_adm(str, enum.Enum):
    DUBLE = "дубль"
    NTKHV = "нтхв"
    DRS = "ДРС"
    NOW_ABONENT = "действующий абонент"
    PARTNERS = "партнеры"
    OTHER = "другое"


class CallStatusEnum(str, enum.Enum):
    NOT_CALLED = "не позвонил"
    NBT = "нбт"
    NTKHV = "нтхв"
    NOT_TARGET = "не целевой"
    APPLICATION = "заявка"
    CALLBACK = "перезвон"


class KnowledgeBaseCategory(str, enum.Enum):
    GENERAL = "general"
    TEAM = "team"


class ConnectionRequestStatusEnum(str, enum.Enum):
    NEW = "NEW"
    PROCESSING = "PROCESSING"
    NEEDS_REWORK = "NEEDS_REWORK"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class ConnectionRequestTypeEnum(str, enum.Enum):
    SALE = "Продажа"
    UPSELL = "Допродажа"


class ConnectionCityEnum(str, enum.Enum):
    MOSCOW = "Москва"
    MOSCOW_REGION = "МО"
    REGIONS = "Регионы"


class ConnectionTechnologyEnum(str, enum.Enum):
    FTTX = "FTTx"
    GPON = "GPON"
    DSL = "DSL"
    DOCSIS = "Docsis"
    OTHER = "Другое"


class ConnectionSourceEnum(str, enum.Enum):
    NAUMEN = "Наумен"
    JUSTCALL = "Джаст"
    RESOURCE = "Ресурс"
    OTHER = "Другое"


class RouterOptionEnum(str, enum.Enum):
    NO = "нет"
    RENT = "аренда"
    INSTALLMENT = "рассрочка"
    PURCHASE = "выкуп"


class SetTopBoxOptionEnum(str, enum.Enum):
    NO = "нет"
    INSTALLMENT = "рассрочка"
    PURCHASE = "выкуп"


class SimOptionEnum(str, enum.Enum):
    NO = "нет"
    TRANSFER = "перенос"
    NEW = "новая"


class VideoExternalTypeEnum(str, enum.Enum):
    CYL_HD = "CYL_HD"
    HD_WIFI_SIREN = "HD_WIFI_SIREN"
    CYL_FULL_HD = "CYL_FULL_HD"
    FULL_HD_WIFI = "FULL_HD_WIFI"
    FULL_HD_ZOOM = "FULL_HD_ZOOM"


class VideoInternalTypeEnum(str, enum.Enum):
    HOME = "HOME"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    PREMIUM = "PREMIUM"


class ConnectionCompletionContentEnum(str, enum.Enum):
    SHPD = "ШПД"
    TV = "ТВ"
    SIM = "СИМ"
    VN = "ВН"
    BIRZHA = "Биржа"
    KONVERGENT = "Конвергент"


class ConnectionIncludedStatusEnum(str, enum.Enum):
    INCLUDED = "INCLUDED"
    NOT_INCLUDED = "NOT_INCLUDED"


# --- Interview Enums (Modified and New) ---
class EmploymentTypeEnum(str, enum.Enum):  # Вид занятости
    FULL = "Полная"
    PART_TIME = "Частичная"


class ScheduleTypeEnum(str, enum.Enum):  # График
    TWO_TWO_7H = "2/2 от 7"
    FIVE_TWO_5H = "5/2 от 5"
    TWO_TWO_10H = "2/2 от 10"
    FIVE_TWO_8H = "5/2 от 8"


# MODIFIED: InterviewDocsStatusEnum теперь используется для колонки "Трудоустройство"
class InterviewDocsStatusEnum(str, enum.Enum):
    COLLECTING = "в процессе сбора"
    ISSUES = "проблемы с документами"  # Уточнено
    SENT = "собраны и отправлены"  # Уточнено
    CONTRACT_SIGNED = "договор подписан"  # NEW


# Старый InterviewStatusEnum, переименованный для этапов собеседования (если нужен для внутренней логики)
class InterviewStageEnum(str, enum.Enum):
    NEW = "Новое"
    SCHEDULED = "Назначено"
    KT_PASSED = "Прошел КТ"
    ROLEPLAY_PASSED = "Прошел ролевку"
    EXAM_PASSED = "Прошел экзамен"
    ACCEPTED = "Принят"
    REJECTED = "Отказ"
    NO_SHOW = "Не пришел"


# Новый InterviewStatusEnum для жизненного цикла кандидата (колонка "Статус" в таблице)
class InterviewStatusEnum(str, enum.Enum):
    TRAINING_IN_PROGRESS = "Проходит обучение"
    TRAINING_SUSPENDED = "Обучение приостановлено"
    WORKING = "Работает"
    CHURN_BEFORE_INTERNSHIP = "Отток до выхода на стажировку"
    CHURN_AFTER_INTERNSHIP = "Отток после выхода на стажировку"
    TERMINATED = "Увольнение"


# NEW: Enum для "Результат собеседования"
class InterviewResultEnum(str, enum.Enum):
    AGREED = "Согласен"
    THINKING = "Подумает"
    CANDIDATE_REFUSED = "Отказ кандидата"
    EMPLOYER_REFUSED = "Отказ работодателя"


class MeetingStatusEnum(str, enum.Enum):
    MANDATORY = "mandatory"
    OPTIONAL = "optional"


class ScheduleChangeRequestStatusEnum(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class AutodistributionPriorityEnum(str, enum.Enum):
    NAUMEN = "naumen"
    JUSTCALL = "justcall"


class UserWorkModeEnum(str, enum.Enum):
    AUTODISTRIBUTION = "autodistribution"
    NAUMEN = "naumen"
    JUSTCALL = "justcall"
    RESOURCES = "resources"


class UserDailyStatusEnum(str, enum.Enum):
    SCHEDULED = "scheduled"
    ACTIVE_NAUMEN = "active_naumen"
    ACTIVE_JUSTCALL = "active_justcall"
    ACTIVE_RESOURCES = "active_resources"
    DAY_OFF = "day_off"
    SICK_LEAVE = "sick_leave"
    ABSENT = "absent"
    WORKED = "worked"


class ChatAuthorRoleEnum(str, enum.Enum):
    USER = "user"
    ADMIN = "admin"
    CREATOR = "creator"
    ZAVODCHIK = "zavodchik"
    SUPERVISOR = "supervisor"
    EXPERT = "expert"


# --- Association Tables ---
user_program_assignment = Table(
    'user_program_assignment',
    Base.metadata,
    Column('user_id', Integer, ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
    Column('program_id', Integer, ForeignKey('training_programs.id', ondelete='CASCADE'), primary_key=True),
    Column('assigned_at', DateTime(timezone=True), server_default=func.now())
)

expert_team_assignment = Table(
    'expert_team_assignment',
    Base.metadata,
    Column('expert_id', Integer, ForeignKey('experts.id', ondelete='CASCADE'), primary_key=True),
    Column('team_id', Integer, ForeignKey('commands.id', ondelete='CASCADE'), primary_key=True),
    Column('assigned_at', DateTime(timezone=True), server_default=func.now())
)

zavodchik_team_assignment = Table(
    'zavodchik_team_assignment',
    Base.metadata,
    Column('zavodchik_id', Integer, ForeignKey('zavodchiki.id', ondelete='CASCADE'), primary_key=True),
    Column('team_id', Integer, ForeignKey('commands.id', ondelete='CASCADE'), primary_key=True),
    Column('assigned_at', DateTime(timezone=True), server_default=func.now())
)

meeting_attendance = Table(
    'meeting_attendance',
    Base.metadata,
    Column('meeting_id', Integer, ForeignKey('meetings.id', ondelete='CASCADE'), primary_key=True),
    Column('user_id', Integer, ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
    Column('attended', Boolean, nullable=False, default=False, index=True),
    Column('left_on_time', Boolean, nullable=False, default=False, index=True),
)


# --- Models ---

class Creator(Base):
    __tablename__ = 'creator'
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, nullable=False, unique=True)
    password = Column(String, nullable=False)


class Command(Base):
    __tablename__ = 'commands'
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False, unique=True, index=True)
    autodistribution_priority = Column(SQLAlchemyEnum(AutodistributionPriorityEnum, name="autodistr_priority_enum"),
                                       nullable=False, default=AutodistributionPriorityEnum.NAUMEN)
    autodistribution_top_percent = Column(Integer, nullable=False, default=10, comment="Процент 'топчиков' (0-100)")
    admins = relationship("Admin", back_populates="team")
    users = relationship("User", back_populates="team")
    supervisors = relationship("Supervisor", back_populates="team")
    training_programs = relationship("TrainingProgram", back_populates="team",
        cascade="all, delete-orphan")
    team_kb_articles = relationship(
        "KnowledgeBaseArticle",
        primaryjoin=lambda: and_(Command.id == KnowledgeBaseArticle.team_id,
                                 KnowledgeBaseArticle.category == KnowledgeBaseCategory.TEAM),
        back_populates="team",
        viewonly=True
    )
    recruiters = relationship("Recruiter", back_populates="team", cascade="all, delete-orphan")
    interviews = relationship("Interview", back_populates="team", cascade="all, delete-orphan")
    assigned_experts = relationship("Expert", secondary=expert_team_assignment, back_populates="assigned_teams")
    assigned_zavodchiki = relationship("Zavodchik", secondary=zavodchik_team_assignment,
                                       back_populates="assigned_teams")
    checkpoint_accounts = relationship("CheckpointAccount", back_populates="team", cascade="all, delete-orphan")
    justcall_accounts = relationship("JustCallAccount", back_populates="team", cascade="all, delete-orphan")
    ip_addresses = relationship("IPAddress", back_populates="team", cascade="all, delete-orphan")
    meetings = relationship("Meeting", back_populates="team", cascade="all, delete-orphan")
    chat_messages = relationship("ChatMessage", back_populates="team", cascade="all, delete-orphan")
    chat_mutes = relationship("ChatMute", back_populates="team", cascade="all, delete-orphan")


class Expert(Base):
    __tablename__ = 'experts'
    id = Column(Integer, primary_key=True, index=True)
    fio = Column(String, nullable=False, index=True)
    password = Column(String, nullable=False)
    phone_number = Column(String, nullable=True, index=True)
    telegram = Column(String, nullable=True, index=True)
    assigned_teams = relationship("Command", secondary=expert_team_assignment, back_populates="assigned_experts")
    interviews = relationship("Interview", back_populates="expert")


class Zavodchik(Base):
    __tablename__ = 'zavodchiki'
    id = Column(Integer, primary_key=True, index=True)
    fio = Column(String, nullable=False, index=True)
    password = Column(String, nullable=False)
    phone_number = Column(String, nullable=True, index=True)
    telegram = Column(String, nullable=True, index=True)
    assigned_teams = relationship("Command", secondary=zavodchik_team_assignment,
                                  back_populates="assigned_zavodchiki")


class Recruiter(Base):
    __tablename__ = 'recruiters'
    id = Column(Integer, primary_key=True, index=True)
    fio = Column(String, nullable=False, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False)
    team = relationship("Command", back_populates="recruiters")
    interviews = relationship("Interview", back_populates="recruiter")


class Supervisor(Base):
    __tablename__ = 'supervisors'
    id = Column(Integer, primary_key=True, index=True)
    fio = Column(String, nullable=False, index=True)
    telegram = Column(String, nullable=True, unique=True, index=True)
    phone_number = Column(String, nullable=True, unique=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id'), nullable=False)
    password = Column(String, nullable=False)
    team = relationship("Command", back_populates="supervisors")
    connection_requests = relationship("ConnectionRequest", back_populates="supervisor")
    interviews = relationship("Interview", back_populates="supervisor")


class Admin(Base):
    __tablename__ = 'admins'
    id = Column(Integer, primary_key=True, index=True)
    fio = Column(String, nullable=False)
    telegram = Column(String, nullable=True, unique=True, index=True)
    phone_number = Column(String, nullable=True, unique=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id'), nullable=False)
    password = Column(String, nullable=False)
    one_time_code = Column(String, unique=True, nullable=True)
    used_code = Column(Boolean, default=False)
    permission_level = Column(Integer, nullable=False, default=1, index=True)
    team = relationship("Command", back_populates="admins")
    created_training_programs = relationship("TrainingProgram", foreign_keys="[TrainingProgram.creator_id]",
                                             back_populates="creator")
    created_training_tasks = relationship("TrainingTask", foreign_keys="[TrainingTask.creator_id]",
                                          back_populates="creator")
    created_kb_articles = relationship("KnowledgeBaseArticle", foreign_keys="[KnowledgeBaseArticle.creator_admin_id]",
                                       back_populates="creator_admin")
    conducted_interviews = relationship("Interview", foreign_keys="[Interview.interviewer_admin_id]",
                                        back_populates="interviewer_admin")
    created_checkpoint_accounts = relationship("CheckpointAccount", foreign_keys="[CheckpointAccount.creator_admin_id]",
                                               back_populates="creator_admin")
    created_justcall_accounts = relationship("JustCallAccount", foreign_keys="[JustCallAccount.creator_admin_id]",
                                             back_populates="creator_admin")
    created_ip_addresses = relationship("IPAddress", foreign_keys="[IPAddress.creator_admin_id]",
                                        back_populates="creator_admin")
    created_meetings = relationship("Meeting", foreign_keys="[Meeting.creator_admin_id]",
                                    back_populates="creator_admin")
    processed_schedule_change_requests = relationship("ScheduleChangeRequest",
                                                      foreign_keys="[ScheduleChangeRequest.admin_id]",
                                                      back_populates="admin")
    mentored_users = relationship("User", foreign_keys="[User.mentor_admin_id]", back_populates="mentor_admin")
    mentored_interviews = relationship("Interview", foreign_keys="[Interview.mentor_admin_id]",
                                       back_populates="mentor_admin")
    mentored_calculations = relationship("Calculator", foreign_keys="[Calculator.mentor_admin_id]",
                                         back_populates="mentor_admin")


class User(Base):
    __tablename__ = 'users'
    id = Column(Integer, primary_key=True, index=True)
    fio = Column(String, nullable=False, index=True)
    password = Column(String, nullable=False)
    team_id = Column(Integer, ForeignKey('commands.id'), nullable=False, index=True)
    is_intern = Column(Boolean, default=True, nullable=False, index=True)
    mentor_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True,
                             comment="ID админа-наставника")
    admin_fio = Column(String, nullable=True,
                       comment="DEPRECATED for logic. ФИО наставника (для информации/отображения)")
    date_of_birth = Column(String, nullable=True);
    age = Column(String, nullable=True);
    tg_account = Column(String, nullable=True)
    phone_number = Column(String, index=True, nullable=True);
    mail = Column(String, nullable=True)
    zp_waiting = Column(Integer, default=20000, comment="Сумма в копейках")
    date_of_first_day = Column(String, default="не назначен")
    date_of_first_petition = Column(String, default="ещё не заведена")
    sertificate = Column(String, default="не сдан")
    docs_status = Column(String, default="в процессе")  # Это поле НЕ используется для "Трудоустройства" по новой логике
    login_pass_checkpoint = Column(String, default="не создана уз")
    login_pass_justcall = Column(String, default="не создана уз")
    now_graph = Column(String, default="не загружено")
    next_graph = Column(String, default="не загружено")
    realizations = Column(Integer, default=0)
    now_hours = Column(String, default="0")
    plan_hours = Column(Integer, default=60)
    top = Column(Integer, default=999)
    rate = Column(String, default="0")
    plan_shpd = Column(String, default="5", comment="План ШПД (строка, т.к. legacy)")
    plan_tv = Column(String, default="2", comment="План ТВ (строка, т.к. legacy)")
    plan_kpp = Column(String, default="1", comment="План КПП (строка, т.к. legacy?)")
    plan_vn = Column(String, default="1", comment="План ВН (строка, т.к. legacy)")
    task1 = Column(String, nullable=True)
    task1_getted = Column(Boolean, default=False);
    task1_succes = Column(Boolean, default=False)
    task2 = Column(String, nullable=True);
    task2_getted = Column(Boolean, default=False);
    task2_succes = Column(Boolean, default=False)
    task3 = Column(String, nullable=True);
    task3_getted = Column(Boolean, default=False);
    task3_succes = Column(Boolean, default=False)
    general_comment = Column(String, nullable=True);
    general_comment_getted = Column(Boolean, default=False);
    general_comment_questions = Column(Boolean, default=False)
    date_polevogo = Column(String, default="не назначен")
    time_polevogo = Column(String, nullable=True)
    GPH_status = Column(String, nullable=True)
    is_zam_general = Column(Boolean, default=False)
    work_mode_override = Column(SQLAlchemyEnum(UserWorkModeEnum, name="user_work_mode_enum"), nullable=False,
                                default=UserWorkModeEnum.AUTODISTRIBUTION, index=True)
    team = relationship("Command", back_populates="users")
    mentor_admin = relationship("Admin", foreign_keys=[mentor_admin_id], back_populates="mentored_users")
    training_task_statuses = relationship("UserTrainingTaskStatus", back_populates="user", cascade="all, delete-orphan")
    call_numbers = relationship("CallResourceNumber", back_populates="user", cascade="all, delete-orphan")
    assigned_programs = relationship("TrainingProgram", secondary=user_program_assignment,
                                     back_populates="assigned_users")
    created_connection_requests = relationship("ConnectionRequest", back_populates="operator",
                                               cascade="all, delete-orphan")
    calculator_entry = relationship("Calculator", back_populates="user", cascade="all, delete-orphan", uselist=False)
    attended_meetings = relationship("Meeting", secondary=meeting_attendance, back_populates="attendees")
    schedule_change_requests = relationship("ScheduleChangeRequest", back_populates="user",
                                            cascade="all, delete-orphan")
    current_checkpoint_account = relationship("CheckpointAccount", foreign_keys="[CheckpointAccount.assigned_user_id]",
                                              back_populates="assigned_user", uselist=False)
    current_justcall_account = relationship("JustCallAccount", foreign_keys="[JustCallAccount.assigned_user_id]",
                                            back_populates="assigned_user", uselist=False)
    daily_statuses = relationship("UserDailyStatus", back_populates="user", cascade="all, delete-orphan",
                                  order_by="desc(UserDailyStatus.status_date)")
    current_ip_address = relationship("IPAddress", foreign_keys="[IPAddress.assigned_user_id]",
                                      back_populates="assigned_user", uselist=False)


class General_zam(Base):
    __tablename__ = 'general_zams'
    id = Column(Integer, primary_key=True, index=True)
    fio = Column(String, nullable=False);
    fio_general = Column(String, nullable=True)
    now_graph = Column(String, nullable=True);
    next_graph = Column(String, nullable=True)
    task1 = Column(String, nullable=True);
    task1_getted = Column(Boolean, default=False);
    task1_succes = Column(Boolean, default=False)
    task2 = Column(String, nullable=True);
    task2_getted = Column(Boolean, default=False);
    task2_succes = Column(Boolean, default=False)
    task3 = Column(String, nullable=True);
    task3_getted = Column(Boolean, default=False);
    task3_succes = Column(Boolean, default=False)
    general_comment = Column(String, nullable=True);
    general_comment_getted = Column(Boolean, default=False);
    general_comment_questions = Column(Boolean, default=False)


class Graphic(Base):
    __tablename__ = 'graphic'
    id = Column(Integer, primary_key=True, index=True)
    fio = Column(String, nullable=False, index=True)
    team_name = Column(String, nullable=False, index=True)
    _1_so_skolki = Column(String, nullable=True);
    _1_do_skolki = Column(String, nullable=True);
    _1_time = Column(String, nullable=True)
    _2_so_skolki = Column(String, nullable=True);
    _2_do_skolki = Column(String, nullable=True);
    _2_time = Column(String, nullable=True)
    _3_so_skolki = Column(String, nullable=True);
    _3_do_skolki = Column(String, nullable=True);
    _3_time = Column(String, nullable=True)
    _4_so_skolki = Column(String, nullable=True);
    _4_do_skolki = Column(String, nullable=True);
    _4_time = Column(String, nullable=True)
    _5_so_skolki = Column(String, nullable=True);
    _5_do_skolki = Column(String, nullable=True);
    _5_time = Column(String, nullable=True)
    _6_so_skolki = Column(String, nullable=True);
    _6_do_skolki = Column(String, nullable=True);
    _6_time = Column(String, nullable=True)
    _7_so_skolki = Column(String, nullable=True);
    _7_do_skolki = Column(String, nullable=True);
    _7_time = Column(String, nullable=True)
    _8_so_skolki = Column(String, nullable=True);
    _8_do_skolki = Column(String, nullable=True);
    _8_time = Column(String, nullable=True)
    _9_so_skolki = Column(String, nullable=True);
    _9_do_skolki = Column(String, nullable=True);
    _9_time = Column(String, nullable=True)
    _10_so_skolki = Column(String, nullable=True);
    _10_do_skolki = Column(String, nullable=True);
    _10_time = Column(String, nullable=True)
    _11_so_skolki = Column(String, nullable=True);
    _11_do_skolki = Column(String, nullable=True);
    _11_time = Column(String, nullable=True)
    _12_so_skolki = Column(String, nullable=True);
    _12_do_skolki = Column(String, nullable=True);
    _12_time = Column(String, nullable=True)
    _13_so_skolki = Column(String, nullable=True);
    _13_do_skolki = Column(String, nullable=True);
    _13_time = Column(String, nullable=True)
    _14_so_skolki = Column(String, nullable=True);
    _14_do_skolki = Column(String, nullable=True);
    _14_time = Column(String, nullable=True)
    _15_so_skolki = Column(String, nullable=True);
    _15_do_skolki = Column(String, nullable=True);
    _15_time = Column(String, nullable=True)
    _16_so_skolki = Column(String, nullable=True);
    _16_do_skolki = Column(String, nullable=True);
    _16_time = Column(String, nullable=True)
    _17_so_skolki = Column(String, nullable=True);
    _17_do_skolki = Column(String, nullable=True);
    _17_time = Column(String, nullable=True)
    _18_so_skolki = Column(String, nullable=True);
    _18_do_skolki = Column(String, nullable=True);
    _18_time = Column(String, nullable=True)
    _19_so_skolki = Column(String, nullable=True);
    _19_do_skolki = Column(String, nullable=True);
    _19_time = Column(String, nullable=True)
    _20_so_skolki = Column(String, nullable=True);
    _20_do_skolki = Column(String, nullable=True);
    _20_time = Column(String, nullable=True)
    _21_so_skolki = Column(String, nullable=True);
    _21_do_skolki = Column(String, nullable=True);
    _21_time = Column(String, nullable=True)
    _22_so_skolki = Column(String, nullable=True);
    _22_do_skolki = Column(String, nullable=True);
    _22_time = Column(String, nullable=True)
    _23_so_skolki = Column(String, nullable=True);
    _23_do_skolki = Column(String, nullable=True);
    _23_time = Column(String, nullable=True)
    _24_so_skolki = Column(String, nullable=True);
    _24_do_skolki = Column(String, nullable=True);
    _24_time = Column(String, nullable=True)
    _25_so_skolki = Column(String, nullable=True);
    _25_do_skolki = Column(String, nullable=True);
    _25_time = Column(String, nullable=True)
    _26_so_skolki = Column(String, nullable=True);
    _26_do_skolki = Column(String, nullable=True);
    _26_time = Column(String, nullable=True)
    _27_so_skolki = Column(String, nullable=True);
    _27_do_skolki = Column(String, nullable=True);
    _27_time = Column(String, nullable=True)
    _28_so_skolki = Column(String, nullable=True);
    _28_do_skolki = Column(String, nullable=True);
    _28_time = Column(String, nullable=True)
    _29_so_skolki = Column(String, nullable=True);
    _29_do_skolki = Column(String, nullable=True);
    _29_time = Column(String, nullable=True)
    _30_so_skolki = Column(String, nullable=True);
    _30_do_skolki = Column(String, nullable=True);
    _30_time = Column(String, nullable=True)
    _31_so_skolki = Column(String, nullable=True);
    _31_do_skolki = Column(String, nullable=True);
    _31_time = Column(String, nullable=True)


class Calculator(Base):
    __tablename__ = 'calculators'
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, unique=True, index=True)
    mentor_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True)
    user = relationship("User", back_populates="calculator_entry")
    mentor_admin = relationship("Admin", foreign_keys=[mentor_admin_id], back_populates="mentored_calculations")
    plan_shpd = Column(Integer, nullable=True);
    plan_tv = Column(Integer, nullable=True);
    plan_vn = Column(Integer, nullable=True)
    fact_shpd = Column(Integer, nullable=True, default=0);
    fact_tv = Column(Integer, nullable=True, default=0);
    fact_kpp = Column(Integer, nullable=True, default=0);
    fact_vn = Column(Integer, nullable=True, default=0)
    summa_faktov = Column(Integer, nullable=True, default=0)
    dengi_za_shpd = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    dengi_za_tv = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    plan_procentov_shpd = Column(Float, nullable=True);
    plan_procentov_tv = Column(Float, nullable=True);
    plan_procentov_obsh = Column(Float, nullable=True)
    dengi_za_procent_plan = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    dengi_za_disciplinu = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    dengi_za_perv_mesyac = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    dengi_za_pg = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    summa_deneg = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    summa_summy_s_ndfl = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    dengi_nastavniku = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    fact_minut = Column(Integer, nullable=True, default=0)
    dengi_za_minuty = Column(Integer, nullable=True, default=0, comment="Сумма в копейках")
    itogovaya_summa = Column(Integer, nullable=True, default=0, comment="Итоговая сумма ЗП в копейках")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    __table_args__ = (Index('ix_calculator_mentor_admin_id', 'mentor_admin_id'),)


class CheckpointAccount(Base):
    __tablename__ = 'checkpoint_accounts'
    id = Column(Integer, primary_key=True, index=True)
    creator_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False, index=True)
    login = Column(String, nullable=False, index=True)
    password = Column(String, nullable=False)
    is_occupied = Column(Boolean, nullable=False, default=False, index=True)
    assigned_user_id = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'), nullable=True, unique=True,
                              index=True)
    assigned_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    creator_admin = relationship("Admin", foreign_keys=[creator_admin_id], back_populates="created_checkpoint_accounts")
    team = relationship("Command", back_populates="checkpoint_accounts")
    assigned_user = relationship("User", foreign_keys=[assigned_user_id], back_populates="current_checkpoint_account")
    __table_args__ = (UniqueConstraint('team_id', 'login', name='uq_checkpoint_team_login'),)


class JustCallAccount(Base):
    __tablename__ = 'justcall_accounts'
    id = Column(Integer, primary_key=True, index=True)
    creator_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False, index=True)
    login = Column(String, nullable=False, index=True)
    password = Column(String, nullable=False)
    is_occupied = Column(Boolean, nullable=False, default=False, index=True)
    assigned_user_id = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'), nullable=True, unique=True,
                              index=True)
    assigned_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    creator_admin = relationship("Admin", foreign_keys=[creator_admin_id], back_populates="created_justcall_accounts")
    team = relationship("Command", back_populates="justcall_accounts")
    assigned_user = relationship("User", foreign_keys=[assigned_user_id], back_populates="current_justcall_account")
    __table_args__ = (UniqueConstraint('team_id', 'login', name='uq_justcall_team_login'),)


class IPAddress(Base):
    __tablename__ = 'ip_addresses'
    id = Column(Integer, primary_key=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False, index=True)
    creator_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True)
    assigned_user_id = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True)
    ip_address = Column(String, nullable=False, index=True)
    is_occupied = Column(Boolean, nullable=False, default=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    team = relationship("Command", back_populates="ip_addresses")
    creator_admin = relationship("Admin", foreign_keys=[creator_admin_id], back_populates="created_ip_addresses")
    assigned_user = relationship("User", foreign_keys=[assigned_user_id], back_populates="current_ip_address")
    __table_args__ = (UniqueConstraint('team_id', 'ip_address', name='uq_ip_team_address'),)


class Meeting(Base):
    __tablename__ = 'meetings'
    id = Column(Integer, primary_key=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False, index=True)
    creator_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True)
    name = Column(String, nullable=False, index=True)
    description = Column(Text, nullable=True)
    status = Column(SQLAlchemyEnum(MeetingStatusEnum, name="meeting_status_enum"), nullable=False,
                    default=MeetingStatusEnum.MANDATORY, index=True)
    start_time = Column(DateTime(timezone=True), nullable=False, index=True)
    end_time = Column(DateTime(timezone=True), nullable=True, index=True)
    meeting_link = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    team = relationship("Command", back_populates="meetings")
    creator_admin = relationship("Admin", foreign_keys=[creator_admin_id], back_populates="created_meetings")
    attendees = relationship("User", secondary=meeting_attendance, back_populates="attended_meetings")


class ScheduleChangeRequest(Base):
    __tablename__ = 'schedule_change_requests'
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    request_date = Column(Date, nullable=False, index=True)
    requested_start_time = Column(String, nullable=False)
    requested_end_time = Column(String, nullable=False)
    reason = Column(Text, nullable=False)
    status = Column(SQLAlchemyEnum(ScheduleChangeRequestStatusEnum, name="sched_change_req_status_enum"),
                    nullable=False, default=ScheduleChangeRequestStatusEnum.PENDING, index=True)
    admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True)
    processed_at = Column(DateTime(timezone=True), nullable=True)
    admin_notes = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    user = relationship("User", back_populates="schedule_change_requests")
    admin = relationship("Admin", foreign_keys=[admin_id], back_populates="processed_schedule_change_requests")
    __table_args__ = (Index('ix_schedule_change_request_user_date', 'user_id', 'request_date'),
                      Index('ix_schedule_change_request_status', 'status'),)


class UserDailyStatus(Base):
    __tablename__ = 'user_daily_statuses'
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    status_date = Column(Date, nullable=False, index=True)
    status = Column(SQLAlchemyEnum(UserDailyStatusEnum, name="user_daily_status_enum"), nullable=False, index=True,
                    default=UserDailyStatusEnum.SCHEDULED)
    assigned_account_type = Column(SQLAlchemyEnum(AutodistributionPriorityEnum, name="assigned_acc_type_enum"),
                                   nullable=True)
    assigned_checkpoint_account_id = Column(Integer, ForeignKey('checkpoint_accounts.id', ondelete='SET NULL'),
                                            nullable=True)
    assigned_justcall_account_id = Column(Integer, ForeignKey('justcall_accounts.id', ondelete='SET NULL'),
                                          nullable=True)
    status_updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    can_request_schedule_change = Column(Boolean, default=True, nullable=False,
                                         comment="Может ли юзер подать заявку на след. день?")
    user = relationship("User", back_populates="daily_statuses")
    assigned_checkpoint_account = relationship("CheckpointAccount", foreign_keys=[assigned_checkpoint_account_id])
    assigned_justcall_account = relationship("JustCallAccount", foreign_keys=[assigned_justcall_account_id])
    __table_args__ = (UniqueConstraint('user_id', 'status_date', name='uq_user_daily_status_date'),
                      Index('ix_user_daily_status_user_date', 'user_id', 'status_date'),)


class KnowledgeBaseArticle(Base):
    __tablename__ = 'knowledge_base_articles'
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, nullable=False, index=True)
    content = Column(Text, nullable=False)
    category = Column(SQLAlchemyEnum(KnowledgeBaseCategory, name="knowledge_base_category_enum"), nullable=False,
                      index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='SET NULL'), nullable=True, index=True)
    creator_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    creator_admin = relationship("Admin", foreign_keys=[creator_admin_id], back_populates="created_kb_articles")
    team = relationship("Command", foreign_keys=[team_id], back_populates="team_kb_articles")
    __table_args__ = (Index('ix_kb_category_team', 'category', 'team_id'),)


class ConnectionRequest(Base):
    __tablename__ = 'connection_requests'
    id = Column(Integer, primary_key=True, index=True)
    request_type = Column(SQLAlchemyEnum(ConnectionRequestTypeEnum, name="conn_req_type_enum"), nullable=False,
                          index=True)
    city = Column(SQLAlchemyEnum(ConnectionCityEnum, name="conn_city_enum"), nullable=False, index=True)
    connection_type = Column(SQLAlchemyEnum(ConnectionTechnologyEnum, name="conn_tech_enum"), nullable=True, index=True)
    request_source = Column(SQLAlchemyEnum(ConnectionSourceEnum, name="conn_source_enum"), nullable=True, index=True)
    fio = Column(String, nullable=False, index=True)
    phone_number = Column(String, nullable=False, index=True)
    phone_number2 = Column(String, nullable=True, index=True)
    connection_address = Column(Text, nullable=False)
    connection_date1 = Column(Date, nullable=False)
    connection_interval1 = Column(String, nullable=False)
    connection_date2 = Column(Date, nullable=True)
    connection_interval2 = Column(String, nullable=True)
    tariff_name = Column(String, nullable=False, index=True)
    speed = Column(Integer, nullable=True)
    router_option = Column(SQLAlchemyEnum(RouterOptionEnum, name="router_opt_enum"), default=RouterOptionEnum.NO)
    settopbox_option = Column(SQLAlchemyEnum(SetTopBoxOptionEnum, name="stb_opt_enum"), default=SetTopBoxOptionEnum.NO)
    settopbox_count = Column(Integer, default=0)
    sim_option = Column(SQLAlchemyEnum(SimOptionEnum, name="sim_opt_enum"), default=SimOptionEnum.NO)
    sim_count = Column(Integer, default=0)
    video_external_count = Column(Integer, default=0)
    video_internal_count = Column(Integer, default=0)
    video_external_type = Column(SQLAlchemyEnum(VideoExternalTypeEnum, name="video_ext_type_enum", create_type=True),
                                 nullable=True)
    video_internal_type = Column(SQLAlchemyEnum(VideoInternalTypeEnum, name="video_int_type_enum", create_type=True),
                                 nullable=True)
    speaker_neo_count = Column(Integer, default=0)
    speaker_mini_count = Column(Integer, default=0)
    speaker_bolshaya_count = Column(Integer, default=0)
    speaker_pro_count = Column(Integer, default=0)
    supervisor_id = Column(Integer, ForeignKey('supervisors.id', ondelete='SET NULL'), nullable=True, index=True)
    operator_id = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True)
    user_notes = Column(Text, nullable=True)
    status = Column(SQLAlchemyEnum(ConnectionRequestStatusEnum, name="conn_req_status_enum"), nullable=False,
                    default=ConnectionRequestStatusEnum.NEW, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    processed_at = Column(DateTime(timezone=True), nullable=True)
    admin_notes = Column(Text, nullable=True)
    cancel_reason = Column(Text, nullable=True)
    completion_id = Column(String, nullable=True, index=True, unique=True)
    completion_content = Column(JSONB, nullable=True)
    completion_admin_notes = Column(Text, nullable=True)
    included_status = Column(SQLAlchemyEnum(ConnectionIncludedStatusEnum, name="conn_incl_status_enum"), nullable=True,
                             index=True)
    included_status_updated_at = Column(DateTime(timezone=True), nullable=True)
    operator = relationship("User", back_populates="created_connection_requests")
    supervisor = relationship("Supervisor", back_populates="connection_requests")
    __table_args__ = (
        Index('ix_connection_request_status_operator', 'status', 'operator_id'),
        Index('ix_connection_request_created_at', 'created_at'),
        Index('ix_gin_connection_request_completion_content', 'completion_content', postgresql_using='gin'),
        Index('ix_connection_request_included_status', 'included_status'),
    )


class Interview(Base):
    __tablename__ = 'interviews'
    id = Column(Integer, primary_key=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False, index=True)
    recruiter_id = Column(Integer, ForeignKey('recruiters.id', ondelete='SET NULL'), nullable=True, index=True)
    supervisor_id = Column(Integer, ForeignKey('supervisors.id', ondelete='SET NULL'), nullable=True, index=True)
    expert_id = Column(Integer, ForeignKey('experts.id', ondelete='SET NULL'), nullable=True, index=True)
    interviewer_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True)
    mentor_admin_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True, index=True)

    team = relationship("Command", back_populates="interviews")
    recruiter = relationship("Recruiter", back_populates="interviews")
    supervisor = relationship("Supervisor", back_populates="interviews")
    expert = relationship("Expert", back_populates="interviews")
    interviewer_admin = relationship("Admin", foreign_keys=[interviewer_admin_id],
                                     back_populates="conducted_interviews")
    mentor_admin = relationship("Admin", foreign_keys=[mentor_admin_id], back_populates="mentored_interviews")

    interview_date = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)  # Дата
    agent_fio = Column(String, nullable=False, index=True)  # ФИО
    kt = Column(String, nullable=True)  # КТ
    telegram = Column(String, nullable=True, index=True)  # Телеграмм
    age = Column(Integer, nullable=True)  # Возраст
    employment_type = Column(SQLAlchemyEnum(EmploymentTypeEnum, name="employment_type_enum_v3"),
                             nullable=True)  # Вид занятости. name="..._v3" т.к. значения менялись
    schedule_type = Column(SQLAlchemyEnum(ScheduleTypeEnum, name="schedule_type_enum"), nullable=True)  # График

    expected_salary_min = Column(Integer, nullable=True, comment="ЗП min в копейках")  # ЗП min
    expected_salary_max = Column(Integer, nullable=True, comment="ЗП max в копейках")  # ЗП max

    sales_experience_years = Column(Float, nullable=True)  # Опыт (лет)
    comment = Column(Text, nullable=True)  # Комментарий

    # Кто проводил - interviewer_admin_id (уже есть)

    result = Column(SQLAlchemyEnum(InterviewResultEnum, name="interview_result_enum_v2"), nullable=True,
                    index=True)  # Результат собеседования. name="..._v2"

    # Статус (жизненного цикла)
    status = Column(SQLAlchemyEnum(InterviewStatusEnum, name="interview_status_enum_v3"), nullable=True, index=True,
                    default=None)  # name="..._v3"

    # Поле `status_stage` для старой логики этапов собеседования (если нужно сохранить)
    # status_stage = Column(SQLAlchemyEnum(InterviewStageEnum, name="interview_stage_enum"), nullable=False, default=InterviewStageEnum.NEW, index=True)

    online_university_date = Column(Date, nullable=True)  # Дата ОУ
    training_date_1 = Column(Date, nullable=True)  # Дата 1 обучения
    training_date_2 = Column(Date, nullable=True)  # Дата 2 обучения
    first_day_date = Column(Date, nullable=True)  # Дата 1 дня
    first_application_date = Column(Date, nullable=True)  # Дата 1й заявки

    # Трудоустройство (используем обновленный InterviewDocsStatusEnum)
    docs_status = Column(SQLAlchemyEnum(InterviewDocsStatusEnum, name="interview_docs_status_enum_v2"), nullable=True,
                         index=True)  # name="..._v2"

    # Наставник - mentor_admin_id (уже есть)
    # Супервайзер - supervisor_id (уже есть)
    # Эксперт - expert_id (уже есть)

    created_at = Column(DateTime(timezone=True), server_default=func.now())  # Создано
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())  # Обновлено

    __table_args__ = (
        Index('ix_interview_team_status_v3', 'team_id', 'status'),
        Index('ix_interview_agent_fio', 'agent_fio'),
        Index('ix_interview_mentor_admin', 'mentor_admin_id'),
        Index('ix_interview_result_v2', 'result'),
        Index('ix_interview_docs_status_v2', 'docs_status'),
    )


class TrainingProgram(Base):
    __tablename__ = 'training_programs'
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    category = Column(SQLAlchemyEnum(ProgramCategoryEnum, name="program_category_enum"), nullable=False,
                      default=ProgramCategoryEnum.INTERN, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False, index=True)
    creator_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True)
    is_active = Column(Boolean, default=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    team = relationship("Command", back_populates="training_programs")
    creator = relationship("Admin", foreign_keys=[creator_id], back_populates="created_training_programs")
    tasks = relationship("TrainingTask", back_populates="program", cascade="all, delete-orphan",
                         order_by="TrainingTask.order_number")
    assigned_users = relationship("User", secondary=user_program_assignment, back_populates="assigned_programs")
    __table_args__ = (UniqueConstraint('team_id', 'name', name='uq_team_program_name'),)


class TrainingTask(Base):
    __tablename__ = 'training_tasks'
    id = Column(Integer, primary_key=True, index=True)
    program_id = Column(Integer, ForeignKey('training_programs.id', ondelete='CASCADE'), nullable=False, index=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    order_number = Column(Integer, nullable=False, index=True)
    creator_id = Column(Integer, ForeignKey('admins.id', ondelete='SET NULL'), nullable=True)
    is_active = Column(Boolean, default=True)
    program = relationship("TrainingProgram", back_populates="tasks")
    creator = relationship("Admin", foreign_keys=[creator_id], back_populates="created_training_tasks")
    user_statuses = relationship("UserTrainingTaskStatus", back_populates="task", cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint('program_id', 'order_number', name='uq_program_task_order'),)


class UserTrainingTaskStatus(Base):
    __tablename__ = 'user_training_task_status'
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    task_id = Column(Integer, ForeignKey('training_tasks.id', ondelete='CASCADE'), nullable=False)
    status = Column(SQLAlchemyEnum(TrainingTaskStatusEnum, name="training_task_status_enum"), nullable=False,
                    default=TrainingTaskStatusEnum.PENDING)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    user = relationship("User", back_populates="training_task_statuses")
    task = relationship("TrainingTask", back_populates="user_statuses")
    __table_args__ = (UniqueConstraint('user_id', 'task_id', name='uq_user_training_task_status'),
                      Index('ix_user_training_task_status_user_id', 'user_id'),
                      Index('ix_user_training_task_status_task_id', 'task_id'),
                      Index('ix_user_training_task_status_status', 'status'),)


class CallResourceNumber(Base):
    __tablename__ = 'call_resource_numbers'
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    phone_number = Column(String, nullable=False, index=True)
    status = Column(SQLAlchemyEnum(CallStatusEnum, name="call_status_enum"), nullable=False,
                    default=CallStatusEnum.NOT_CALLED, index=True)
    status_changed_at = Column(DateTime(timezone=True), nullable=True)
    last_updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    user = relationship("User", back_populates="call_numbers")
    __table_args__ = (UniqueConstraint('user_id', 'phone_number', name='uq_user_phone_number'),
                      Index('ix_call_resource_number_status', 'status'),)


class TechPossibilityMoscow(Base):
    __tablename__ = 'tech_possibility_moscow'
    id = Column(Integer, primary_key=True)
    address = Column(Text, nullable=False)
    address_tsv = Column(TSVECTOR, Computed("to_tsvector('russian', address)", persisted=True))
    ports = Column(Integer, nullable=False, default=0, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        Index('ix_tech_possibility_moscow_address_tsv', 'address_tsv', postgresql_using='gin'),
        Index('ix_tech_possibility_moscow_address_trgm', 'address', postgresql_ops={'address': 'gin_trgm_ops'},
              postgresql_using='gin'),
    )


class TechPossibilityMO(Base):
    __tablename__ = 'tech_possibility_mo'
    id = Column(Integer, primary_key=True)
    city = Column(String, nullable=False, index=True)
    address = Column(Text, nullable=False)
    address_tsv = Column(TSVECTOR, Computed("to_tsvector('russian', city || ' ' || address)", persisted=True))
    ports = Column(Integer, nullable=False, default=0, index=True)
    switch_1gb = Column(Boolean, nullable=False, default=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        Index('ix_tech_possibility_mo_address_tsv', 'address_tsv', postgresql_using='gin'),
        Index('ix_tech_possibility_mo_address_trgm', 'address', postgresql_ops={'address': 'gin_trgm_ops'},
              postgresql_using='gin'),
    )


class TechPossibilityQwerty(Base):
    __tablename__ = 'tech_possibility_qwerty'
    id = Column(Integer, primary_key=True)
    city = Column(String, nullable=False, index=True)
    address = Column(Text, nullable=False)
    address_tsv = Column(TSVECTOR, Computed("to_tsvector('russian', city || ' ' || address)", persisted=True))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        Index('ix_tech_possibility_qwerty_address_tsv', 'address_tsv', postgresql_using='gin'),
        Index('ix_tech_possibility_qwerty_address_trgm', 'address', postgresql_ops={'address': 'gin_trgm_ops'},
              postgresql_using='gin'),
    )


class ChatMessage(Base):
    __tablename__ = 'chat_messages'
    id = Column(Integer, primary_key=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False, index=True)
    content = Column(String(500), nullable=False)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    author_id = Column(Integer, nullable=False, index=True)
    author_display_name = Column(String, nullable=False)
    author_role_enum = Column(SQLAlchemyEnum(ChatAuthorRoleEnum, name="chat_author_role_enum"), nullable=False,
                              index=True)
    team = relationship("Command", back_populates="chat_messages")
    __table_args__ = (
        Index('ix_chat_message_team_timestamp', 'team_id', 'timestamp'),
    )


class ChatMute(Base):
    __tablename__ = 'chat_mutes'
    id = Column(Integer, primary_key=True, index=True)
    team_id = Column(Integer, ForeignKey('commands.id', ondelete='CASCADE'), nullable=False)
    muted_author_id = Column(Integer, nullable=False)
    muted_author_role_enum = Column(SQLAlchemyEnum(ChatAuthorRoleEnum, name="chat_muted_author_role_enum"),
                                    nullable=False)
    muted_by_id = Column(Integer, nullable=False)
    muted_by_role_enum = Column(SQLAlchemyEnum(ChatAuthorRoleEnum, name="chat_muted_by_role_enum"),
                                nullable=False)
    muted_at = Column(DateTime(timezone=True), server_default=func.now())
    reason = Column(String, nullable=True)
    team = relationship("Command", back_populates="chat_mutes")
    __table_args__ = (
        UniqueConstraint('team_id', 'muted_author_id', 'muted_author_role_enum', name='uq_chat_mute_author_in_team'),
        Index('ix_chat_mute_team_author', 'team_id', 'muted_author_id', 'muted_author_role_enum'),
    )


async def init_db(async_engine):
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logging.info("Database tables checked/created successfully (async).")


async def create_team_with_adaptation(db: AsyncSession, team_name: str, creating_admin_id: int) -> Command:
    # Асинхронная версия
    existing_team_stmt = select(Command).filter(Command.name == team_name)
    existing_team = (await db.execute(existing_team_stmt)).scalar_one_or_none()
    if existing_team:
        logging.warning(f"Attempted to create team with existing name: {team_name}")
        raise ValueError(f"Команда с именем '{team_name}' уже существует.")

    admin_exists = await db.get(Admin, creating_admin_id)
    if not admin_exists:
        logging.error(f"Admin with ID {creating_admin_id} not found for creating team '{team_name}'.")
        raise ValueError(f"Создающий администратор с ID {creating_admin_id} не найден.")

    new_team = Command(name=team_name)
    db.add(new_team)
    adaptation_program = None

    try:
        await db.flush()  # Flush to get new_team.id
        logging.info(f"Flushed new team '{team_name}' with tentative ID {new_team.id}.")

        adaptation_program = TrainingProgram(
            name='Адаптация',
            description='Базовая программа адаптации для новых сотрудников.',
            category=ProgramCategoryEnum.INTERN,
            team_id=new_team.id,
            creator_id=creating_admin_id  # или None, если creator_id не обязателен или ставится другим способом
        )
        db.add(adaptation_program)
        logging.info(f"Added 'Адаптация' program for team '{team_name}'.")

        await db.commit()
        logging.info(f"Successfully committed new team '{team_name}' (ID: {new_team.id}) and 'Адаптация' program.")

        await db.refresh(new_team)
        if adaptation_program: await db.refresh(adaptation_program)

        return new_team
    except Exception as e:
        await db.rollback()
        logging.error(f"Failed to create team '{team_name}' with Adaptation program: {e}", exc_info=True)
        raise Exception(f"Ошибка при создании команды '{team_name}': {e}")


async def assign_user_to_adaptation(db: AsyncSession, user_id: int, team_id: int):
    user = await db.get(User, user_id)
    if not user:
        logging.warning(f"User with ID {user_id} not found for adaptation assignment.")
        return
    if not user.is_intern:
        logging.info(f"User {user_id} ({user.fio}) is not an intern, skipping adaptation.")
        return

    stmt_program = select(TrainingProgram).options(selectinload(TrainingProgram.tasks)) \
        .filter(TrainingProgram.team_id == team_id,
                TrainingProgram.name == 'Адаптация',
                TrainingProgram.category == ProgramCategoryEnum.INTERN,
                TrainingProgram.is_active == True)
    adaptation_program_result = await db.execute(stmt_program)
    adaptation_program = adaptation_program_result.scalar_one_or_none()

    if not adaptation_program:
        logging.warning(
            f"Active 'Adaptation' program for INTERN not found for team {team_id}. Cannot assign user {user_id}.")
        return

    # Проверка, назначен ли уже пользователь на программу
    stmt_assignment_check = select(user_program_assignment.c.user_id) \
        .filter(user_program_assignment.c.user_id == user_id,
                user_program_assignment.c.program_id == adaptation_program.id)
    is_assigned_result = await db.execute(stmt_assignment_check)
    is_assigned = is_assigned_result.scalar_one_or_none()

    assignment_done_in_this_run = False
    if not is_assigned:
        try:
            assign_stmt = user_program_assignment.insert().values(user_id=user_id, program_id=adaptation_program.id)
            await db.execute(assign_stmt)
            assignment_done_in_this_run = True  # Флаг, что назначение произошло именно в этом вызове
            logging.info(f"Assigned user {user_id} to Adaptation program {adaptation_program.id}.")
        except Exception as e:
            await db.rollback()
            logging.error(f"Failed to assign user {user_id} to Adaptation {adaptation_program.id}: {e}", exc_info=True)
            # Можно пробросить исключение дальше или просто вернуть None/False
            raise Exception(f"Ошибка БД при назначении {user_id} на Адаптацию: {e}")

    tasks_to_create_status = []
    if adaptation_program.tasks:
        # Получаем ID задач, для которых у пользователя уже есть статусы
        stmt_existing_statuses = select(UserTrainingTaskStatus.task_id) \
            .filter(UserTrainingTaskStatus.user_id == user_id,
                    UserTrainingTaskStatus.task_id.in_([t.id for t in adaptation_program.tasks]))
        existing_statuses_result = await db.execute(stmt_existing_statuses)
        existing_task_ids = {row.task_id for row in existing_statuses_result.mappings().all()}

        for task in adaptation_program.tasks:
            if task.is_active and task.id not in existing_task_ids:
                tasks_to_create_status.append(
                    UserTrainingTaskStatus(user_id=user_id, task_id=task.id, status=TrainingTaskStatusEnum.PENDING)
                )

    if tasks_to_create_status:
        try:
            db.add_all(tasks_to_create_status)
            # Коммитим только если были созданы статусы ИЛИ было сделано назначение
            await db.commit()
            logging.info(
                f"Created {len(tasks_to_create_status)} task statuses for user {user_id} in Adaptation {adaptation_program.id}.")
        except Exception as e:
            await db.rollback()
            logging.error(f"Failed to create task statuses for user {user_id}: {e}", exc_info=True)
            # Если назначение было сделано, но статусы не создались, нужно решить, откатывать ли назначение
            # В данном случае, если назначение уже было сделано, оно останется.
            # Если назначение сделано в ЭТОМ вызове, то оно откатится из-за rollback выше (если была ошибка назначения).
            # Если назначение было сделано в ЭТОМ вызове, И статусы НЕ создались, то db.commit() ниже не вызовется.
    elif assignment_done_in_this_run:  # Если назначение было сделано в этом запуске, но статусы задач не создавались
        try:
            await db.commit()
        except Exception as e:
            await db.rollback()
            logging.error(f"Failed to commit assignment (only) for user {user_id}: {e}", exc_info=True)
            raise Exception(f"Ошибка БД при коммите назначения {user_id}: {e}")