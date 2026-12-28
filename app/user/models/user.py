# app/user/models/user.py
from sqlalchemy import Boolean, Column, Integer, Float, DateTime, String, func, ForeignKey
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import object_session, relationship
from app.database import Base
from app.user.models.client import Client

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    # The HOME tenant. Class-level queries on User.client_id mean this column.
    home_client_id = Column("client_id", String, index=True, nullable=False)
    username = Column(String, unique=True, index=True, nullable=False)
    email = Column(String, unique=True, nullable=False)
    phone_number = Column(String, nullable=True)
    first_name = Column(String, nullable=True)
    last_name = Column(String, nullable=True)

    hashed_password = Column(String, nullable=False)

    
    # ✅ New image field
    image_url = Column(String, nullable=True)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    is_active = Column(Boolean, default=True, nullable=False)
 
    # ✅ Relationship to creator
    created_by = relationship("User", remote_side=[id], backref="created_users")

    # Relationships
    user_roles = relationship("UserRole", foreign_keys="UserRole.user_id", back_populates="user", cascade="all, delete-orphan")

    devices_hydro = relationship("HydroDevice", back_populates="user", cascade="all, delete-orphan")
    # On an instance, client_id and roles follow the tenant selected for this request (tenant_context.act_in).
    @hybrid_property
    def client_id(self):
        return self.__dict__.get("_active_client_id") or self.home_client_id

    @client_id.inplace.setter
    def _set_client_id(self, value):
        self.home_client_id = value

    @client_id.inplace.expression
    @classmethod
    def _client_id_column(cls):
        return cls.home_client_id

    @property
    def is_guest(self) -> bool:
        """Acting in a tenant other than the home one."""
        return self.client_id != self.home_client_id

    @property
    def home_roles(self):
        return [user_role.role for user_role in self.user_roles if user_role.role.is_active]

    @property
    def roles(self):
        """Get all roles for this user in the tenant they are acting in"""
        active = self.__dict__.get("_active_roles")
        if active is None:
            return self.home_roles
        return [role for role in active if role.is_active]

    def owns_personally(self, owner_id, owner_client_id) -> bool:
        """May a row that is `user_id`-owned be used? Not from another tenant."""
        if self.is_guest or owner_id != self.id:
            return False
        if owner_client_id in (None, self.home_client_id):
            return True
        session = object_session(self)          # a legacy value that names no tenant is still the owner's row
        return session is not None and session.get(Client, owner_client_id) is None
    
    def has_role(self, role_name: str) -> bool:
        """Check if user has a specific role"""
        return any(role.name == role_name for role in self.roles)
    
    def is_super_admin(self) -> bool:
        """Check if user is a super admin"""
        return self.has_role("super_admin")
    
    def is_admin(self) -> bool:
        """Check if user is an admin (including super admin)"""
        return self.has_role("super_admin") or self.has_role("admin")
    
    def has_permission(self, permission: str) -> bool:
        """Check if user has a specific permission through any of their roles"""
        import json
        # Super admin has all permissions
        if self.is_super_admin():
            return True
            
        for role in self.roles:
            if role.permissions:
                try:
                    permissions = json.loads(role.permissions)
                    if "*" in permissions or permission in permissions:
                        return True
                except (json.JSONDecodeError, TypeError):
                    continue
        return False


