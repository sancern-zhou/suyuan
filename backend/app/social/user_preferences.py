"""
用户偏好与用户级开关存储。

保留 assistant_name / assistant_personality 键兼容既有偏好文件；当前消费方是
插件开关（plugin_enabled）、助手入口（assistant_entry）以及执法备考的助教名称。
个人记忆工作区由 MemoryStore / MemoryScope 管理，本模块不再创建或读写
soul.md / USER.md。
"""

import json
from pathlib import Path
from typing import Optional, Dict, Any
from datetime import datetime
import structlog
from app.utils.path_config import get_social_dir

logger = structlog.get_logger(__name__)


class UserPreferences:
    """用户偏好与用户级开关配置。"""

    def __init__(
        self,
        user_id: str,
        data_dir: Optional[Path] = None
    ):
        """
        初始化用户偏好配置

        Args:
            user_id: 用户ID（格式：{channel}:{bot_account}:{sender_id}）
            data_dir: 数据目录
        """
        self.user_id = user_id
        social_dir = get_social_dir()
        self.data_dir = data_dir or (social_dir / "preferences")
        self.data_dir.mkdir(parents=True, exist_ok=True)

        # 用户ID转换（避免特殊字符）
        safe_user_id = user_id.replace(":", "_")
        self.preferences_file = self.data_dir / f"{safe_user_id}.json"

        # 默认偏好（助理定义模式）
        self._preferences = {
            "assistant_name": "智能助手",
            "assistant_personality": "友善、专业、简洁",
            "created_at": None,
            "updated_at": None
        }

        # 加载已有偏好
        self._load()

        # ✅ 新增：定时任务文件路径（HEARTBEAT.md）
        self.heartbeat_dir = social_dir / "heartbeat"
        self.heartbeat_dir.mkdir(parents=True, exist_ok=True)
        safe_user_id_for_heartbeat = user_id.replace(":", "_")
        self.heartbeat_path = self.heartbeat_dir / safe_user_id_for_heartbeat
        self.heartbeat_path.mkdir(parents=True, exist_ok=True)

        self.heartbeat_file = self.heartbeat_path / "HEARTBEAT.md"

    def _load(self) -> None:
        """从文件加载用户偏好"""
        if self.preferences_file.exists():
            try:
                with open(self.preferences_file, 'r', encoding='utf-8') as f:
                    saved = json.load(f)
                    self._preferences.update(saved)
                logger.debug("preferences_loaded", user_id=self.user_id)
            except Exception as e:
                logger.error("failed_to_load_preferences",
                           user_id=self.user_id,
                           error=str(e))

    def _write_preferences(self) -> None:
        """落盘；IO 错误直接抛出，由调用方决定是否吞掉。"""
        self._preferences["updated_at"] = datetime.now().isoformat()
        if not self._preferences["created_at"]:
            self._preferences["created_at"] = self._preferences["updated_at"]

        with open(self.preferences_file, 'w', encoding='utf-8') as f:
            json.dump(self._preferences, f, ensure_ascii=False, indent=2)

    def get_plugin_overrides(self) -> Dict[str, bool]:
        """用户对插件启用状态的覆盖：插件 id → 是否启用。

        未登记的插件取项目默认（见 app/agent/plugins）。只有布尔值生效，
        文件里的其他形态一律忽略。
        """
        overrides = self._preferences.get("plugin_enabled")
        if not isinstance(overrides, dict):
            return {}
        return {
            str(plugin_id): bool(value)
            for plugin_id, value in overrides.items()
            if isinstance(value, bool)
        }

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> None:
        """覆盖一个插件的启用状态并落盘；保存失败会抛出，不静默丢弃用户操作。

        插件开关独立于助理人设偏好。
        """
        overrides = self._preferences.get("plugin_enabled")
        if not isinstance(overrides, dict):
            overrides = {}
        overrides[plugin_id] = bool(enabled)
        self._preferences["plugin_enabled"] = overrides
        self._write_preferences()

    def get_preferences(self) -> Dict[str, Any]:
        """
        获取用户偏好配置

        Returns:
            偏好配置字典
        """
        return self._preferences.copy()

    def set_preferences(self, **kwargs) -> None:
        """
        设置用户偏好（助理定义模式 + 助手入口）

        Args:
            **kwargs: 偏好键值对（assistant_name/assistant_personality/assistant_entry）
        """
        valid_keys = {"assistant_name", "assistant_personality", "assistant_entry"}
        for key, value in kwargs.items():
            if key in valid_keys:
                self._preferences[key] = value
            else:
                logger.warning("invalid_preference_key",
                             user_id=self.user_id,
                             key=key)

        self._write_preferences()
