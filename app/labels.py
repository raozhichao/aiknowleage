"""User-facing labels. Codes stay in English; these strings are Chinese UI copy."""

ITEM_TYPES = [
    ("markdown", "Markdown"),
    ("pdf", "PDF"),
    ("word", "Word"),
    ("video", "视频"),
    ("image", "图片"),
    ("model3d", "三维模型"),
    ("other", "其他文件"),
    ("github", "GitHub 仓库"),
]

ITEM_TYPE_LABEL = dict(ITEM_TYPES)

STATUS_LABEL = {
    "pending": "待审核",
    "published": "已发布",
    "rejected": "已驳回",
    "historical": "历史版本",
    "unpublished": "已下架",
}

ACTION_LABEL = {
    "submit": "投稿", "first_review": "初审通过", "login": "登录",
    "organization": "用户组权限", "policy": "审批配置",
    "download_original": "下载原件",
    "approve": "审批通过",
    "reject": "审批驳回",
    "revoke_membership": "移除空间成员",
    "disable_account": "停用账号",
    "enable_account": "启用账号",
    "permission_change": "变更空间权限",
    "unpublish": "下架",
    "reset_password": "重置密码",
}

KIND_LABEL = {
    "department": "部门",
    "project": "项目",
    "training": "全员培训",
}

RESULT_LABEL = {
    "success": "成功",
    "denied": "拒绝",
}

MSG = {
    "first": "初审通过，等待另一位审核人复核。",
    "submitted": "已提交，等待审核。审核通过前，其他员工搜不到这份资料。",
    "approved": "已发布。有查看权的员工现在可以检索到该资料。",
    "rejected": "已驳回。",
    "unpublished": "已下架。普通员工不能再检索或打开该资料。",
    "created": "已创建。",
    "disabled": "账号已停用，其现有会话将在下一次请求时失效。",
    "enabled": "账号已重新启用。对方需要重新登录。",
    "reset": "密码已重置，对方需要用新密码重新登录。",
    "granted": "空间权限已更新，将在对方的下一次请求时生效。",
    "removed": "已移除成员。对方的下一次请求将失去该空间权限。",
    "version": "新版本已提交。当前已发布版本仍然可用，审核通过后才会切换。",
}
