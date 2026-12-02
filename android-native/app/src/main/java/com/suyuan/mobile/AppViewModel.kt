package com.suyuan.mobile

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File
import android.content.Context
import android.net.Uri
import android.content.ContentValues
import android.os.Environment
import android.os.Build
import android.provider.MediaStore
import android.content.Intent
import android.util.Base64
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.ArrayDeque
import java.util.UUID

data class AttachmentPreview(
    val loading: Boolean = false,
    val text: String? = null,
    val imageBytes: ByteArray? = null,
    val pdfBytes: ByteArray? = null,
    val error: String? = null,
)

data class AppUiState(
    val token: String = "",
    val accountId: String = "",
    val displayName: String = "",
    val sessionId: String? = null,
    val mode: String = "query",
    val modelTier: String = "auto",
    val sessions: List<SessionInfo> = emptyList(),
    val sessionsHasMore: Boolean = false,
    val sessionsLoadingMore: Boolean = false,
    val draft: String = "",
    val messages: List<ChatMessage> = emptyList(),
    val attachments: List<UploadedAttachment> = emptyList(),
    val expandedAttachments: Set<String> = emptySet(),
    val attachmentPreviews: Map<String, AttachmentPreview> = emptyMap(),
    val loading: Boolean = false,
    val workStatus: String? = null,
    val workStartedAtMs: Long? = null,
    val pendingInteraction: AgentQuestionInteraction? = null,
    val questionSubmitting: Boolean = false,
    val error: String? = null,
    val broadcastMessages: List<BroadcastMessage> = emptyList(),
    val unreadBroadcastCount: Int = 0,
    val broadcastLoading: Boolean = false,
    val broadcastError: String? = null,
    val broadcastNextCursor: String? = null,
    val broadcastHasMore: Boolean = false,
    val broadcastLoadingMore: Boolean = false,
    val sharedConversations: List<SharedConversationSummary> = emptyList(),
    val sharedDetail: SharedConversationDetail? = null,
    val sharedLoading: Boolean = false,
    val sharedError: String? = null,
    val sharedSearch: String = "",
    val reportResults: List<ReportResult> = emptyList(),
    val reportUnreadCount: Int = 0,
    val reportLoading: Boolean = false,
    val reportError: String? = null,
    val scheduledTasks: List<ScheduledTask> = emptyList(),
    val scheduledTasksLoading: Boolean = false,
    val taskError: String? = null,
    val taskResults: List<org.json.JSONObject> = emptyList(),
    val taskResultsLoading: Boolean = false,
    val taskPage: Int = 1,
    val taskTotalPages: Int = 0,
    val taskTotal: Int = 0,
    val taskFacets: org.json.JSONObject = org.json.JSONObject(),
    // 公司账号密码登录（与 web 同源，登录页主入口）是否可用：后端验证码代理成功即 true、失败即 false，
    // 登录页据此回落到访问密钥表单。
    val companyLoginAvailable: Boolean = true,
    // 公司账号密码登录的验证码；null 表示尚未加载或加载失败。
    val companyCaptcha: CompanyCaptcha? = null,
    // 平台授权页登录（OIDC 跳转平台授权页，账号密码表单不可用时的公司登录入口）是否可用：
    // 后端 /auth/oidc/config 的 client_id 为空即未启用；后端注册 client 后自动出现，无需发版。
    val companyOidcAvailable: Boolean = false,
) {
    val loggedIn: Boolean get() = token.isNotBlank()
}

private data class PendingTurn(
    val query: String,
    val attachments: List<UploadedAttachment>,
    val sessionId: String?,
    val mode: String,
    val modelTier: String,
    val requestId: String = UUID.randomUUID().toString(),
)

private fun defaultWorkStatus(mode: String) = when (mode) {
    "query" -> "正在准备查询和核验数据"
    "knowledge" -> "正在定位相关知识和依据"
    else -> "正在组织专业分析思路"
}

private fun workStatusForTool(toolName: String): String = when {
    toolName.contains(Regex("search|browse|web|retriev|knowledge", RegexOption.IGNORE_CASE)) -> "正在检索并核验相关资料"
    toolName.contains(Regex("query|sql|database|dataset|monitor|forecast", RegexOption.IGNORE_CASE)) -> "正在查询并核验数据"
    toolName.contains(Regex("chart|visual|plot|image", RegexOption.IGNORE_CASE)) -> "正在生成可视化结果"
    toolName.contains(Regex("report|document|docx|pdf|ppt|slide", RegexOption.IGNORE_CASE)) -> "正在组织交付内容"
    toolName.contains(Regex("read|file|attachment|resource", RegexOption.IGNORE_CASE)) -> "正在读取任务资料"
    toolName.contains(Regex("write|save|export|download", RegexOption.IGNORE_CASE)) -> "正在整理任务成果"
    toolName.contains(Regex("weather|meteorolog", RegexOption.IGNORE_CASE)) -> "正在分析气象条件"
    toolName.contains(Regex("gis|map|spatial|station", RegexOption.IGNORE_CASE)) -> "正在处理空间信息"
    else -> "正在执行分析步骤"
}

class AppViewModel(
    private val repository: SocialAppRepository,
    private val store: AppSessionStore,
    private val updater: AppUpdater,
) : ViewModel() {
    private val _state = MutableStateFlow(
        AppUiState(store.token(), store.accountId(), store.displayName())
    )
    val state: StateFlow<AppUiState> = _state.asStateFlow()
    val updateState: StateFlow<UpdateState> = updater.state
    private val tokenRefreshMutex = Mutex()

    init {
        // The OkHttp authenticator refreshes sessions behind our back and only
        // touches the store; follow it, or the UI token (and the voice socket)
        // would keep the stale value.
        repository.setSessionRefreshListener(::applyExternalRefresh)
        viewModelScope.launch { updater.checkOnLaunch() }
        viewModelScope.launch { checkCompanyOidcAvailability() }
        viewModelScope.launch { refreshCompanyCaptcha(silent = true) }
    }

    override fun onCleared() {
        repository.setSessionRefreshListener(null)
        super.onCleared()
    }

    private var streamJob: Job? = null
    private val pendingTurns = ArrayDeque<PendingTurn>()
    private var registeredPushCid: String? = null
    private val modeSessionIds = mutableMapOf<String, String>()
    private var recoveryJob: Job? = null
    private var conversationSyncJob: Job? = null
    private var foreground = false
    private var chatVisible = true
    private var syncedSession: String? = null
    private var syncedAccount: String? = null
    private var syncedMessages: List<ChatMessage>? = null
    private var syncedRevision: Long? = null

    fun setChatVisible(visible: Boolean) { chatVisible = visible }

    fun onBackground() {
        foreground = false
        conversationSyncJob?.cancel()
        conversationSyncJob = null
    }

    private fun startConversationSync() {
        foreground = true
        if (conversationSyncJob?.isActive == true) return
        conversationSyncJob = viewModelScope.launch {
            while (isActive && foreground) {
                runCatching { syncConversations() }
                delay(5_000L)
            }
        }
    }

    private suspend fun syncConversations() {
        val before = _state.value
        if (!before.loggedIn) return
        val sessions = repository.sessions(before.token, limit = maxOf(SESSION_PAGE_SIZE, before.sessions.size).coerceAtMost(200))
        if (!foreground || _state.value.accountId != before.accountId || _state.value.token != before.token) return
        _state.value = _state.value.copy(sessions = sessions, sessionsHasMore = sessions.size >= maxOf(SESSION_PAGE_SIZE, before.sessions.size).coerceAtMost(200))
        val current = _state.value
        val sessionId = current.sessionId ?: return
        if (!chatVisible || current.mode != "assistant" || current.loading || streamJob?.isActive == true) return
        if (syncedSession != sessionId || syncedAccount != current.accountId || syncedMessages !== current.messages) {
            syncedRevision = null
        }
        val snapshot = repository.syncAssistantConversation(current.token, sessionId, syncedRevision)
        if (!foreground || !chatVisible || _state.value.accountId != current.accountId || _state.value.token != current.token ||
            _state.value.sessionId != sessionId || _state.value.loading || _state.value.messages !== current.messages) return
        if (!current.questionSubmitting) {
            _state.value = _state.value.copy(pendingInteraction = snapshot.pendingInteraction)
        }
        if (!snapshot.unchanged) {
            val expanded = current.messages.associateBy { it.id }
            _state.value = _state.value.copy(messages = snapshot.messages.map { message ->
                message.copy(expanded = expanded[message.id]?.expanded ?: false)
            })
            // Yield until the new transcript has had an opportunity to render.
            delay(100L)
            if (!foreground || !chatVisible || _state.value.sessionId != sessionId || _state.value.accountId != current.accountId || _state.value.loading) return
            if (snapshot.throughSequence >= 0) {
                repository.readAssistantConversation(current.token, sessionId, snapshot.throughSequence)
                if (_state.value.accountId != current.accountId || _state.value.token != current.token) return
                _state.value = _state.value.copy(sessions = _state.value.sessions.map {
                    if (it.sessionId == sessionId) it.copy(unreadCount = 0) else it
                })
            }
        }
        syncedSession = sessionId; syncedAccount = current.accountId
        syncedMessages = _state.value.messages; syncedRevision = snapshot.revision
    }

    fun checkAppUpdate() {
        viewModelScope.launch { updater.checkOnLaunch() }
    }

    fun dismissUpdate(info: AppUpdateInfo) = updater.dismiss(info)

    fun downloadUpdate(info: AppUpdateInfo, forced: Boolean) = updater.download(info, forced)

    fun canInstallUpdate(): Boolean = updater.canInstallNow()

    fun unknownSourcesIntent(): Intent = updater.unknownSourcesSettingsIntent()

    fun installUpdateIntent(apk: File): Intent = updater.installIntent(apk)

    fun onForeground() {
        if (!_state.value.loggedIn) return
        startConversationSync()
        if (streamJob?.isActive == true) {
            repository.reconnectChat()
            return
        }
        if (recoveryJob?.isActive == true) return
        val saved = store.pendingTurn()
        if (saved == null) {
            val cached = store.pendingQuestionReply()?.let { runCatching { AgentQuestionInteraction.fromJson(org.json.JSONObject(it).getJSONObject("question")) }.getOrNull() }
                ?: store.pendingQuestion()?.let { runCatching { AgentQuestionInteraction.fromJson(org.json.JSONObject(it)) }.getOrNull() }
            if (cached != null && (_state.value.sessionId == null || _state.value.sessionId == cached.sessionId)) {
                if (_state.value.sessionId == null) loadSession(SessionInfo(cached.sessionId, cached.mode, "待回答的对话"))
                else refreshPendingQuestion(cached.sessionId)
            }
            return
        }
        recoveryJob = viewModelScope.launch {
            runCatching {
                val payload = org.json.JSONObject(saved)
                if (payload.optString("request_id").startsWith("answer:")) {
                    store.clearPendingQuestion()
                    store.clearPendingQuestionReply()
                }
                val session = payload.optString("resume_session_id").ifBlank { payload.optString("session_id") }.takeIf { it.isNotBlank() }
                val query = payload.getString("query")
                val history = if (session != null) repository.messages(_state.value.token, session) else emptyList()
                // Replay rebuilds the pending turn, including offline completion.
                val turnIndex = history.indexOfLast { it.id == "app-user:${payload.getString("request_id")}" }
                val earlier = if (turnIndex >= 0) history.take(turnIndex) else history
                val attachments = parseAttachments(payload)
                _state.value = _state.value.copy(sessionId = session, mode = payload.optString("mode", "query"),
                    messages = earlier + ChatMessage("app-user:${payload.getString("request_id")}", "user", questionReplyDisplay(query), attachments),
                    loading = true, error = null, workStatus = "正在恢复后台任务")
                pendingTurns.addFirst(PendingTurn(query, attachments,
                    payload.optString("session_id").takeIf { it.isNotBlank() }, payload.optString("mode", "query"),
                    payload.optString("model_tier", "auto"), payload.getString("request_id")))
                ensureStreamWorker()
            }.onFailure { _state.value = _state.value.copy(error = "暂时无法恢复后台任务，请联网后重试") }
        }
    }

    init {
        val refreshToken = store.refreshToken()
        val needsRefresh = refreshToken.isNotBlank() && store.expiresAt() <= (System.currentTimeMillis() / 1000L) + 60L
        if (needsRefresh) refreshSession(showError = false)
        else if (_state.value.loggedIn) {
            refreshSessions(selectExisting = false)
            refreshBroadcasts()
            refreshScheduledTasks()
        }
    }

    fun updateDraft(value: String) = _state.value.let { _state.value = it.copy(draft = value, error = null) }

    private fun refreshPendingQuestion(sessionId: String) {
        viewModelScope.launch {
            // Re-submit a persisted decision if the process died between server
            // acknowledgement and local handoff. The endpoint is idempotent.
            val retry = store.pendingQuestionReply()?.let { runCatching { org.json.JSONObject(it) }.getOrNull() }
            if (retry != null && !_state.value.questionSubmitting && _state.value.sessionId == sessionId) {
                val cached = runCatching { AgentQuestionInteraction.fromJson(retry.getJSONObject("question")) }.getOrNull()
                if (cached?.sessionId == sessionId) {
                    val answers = retry.getJSONArray("answers").let { values -> (0 until values.length()).map { index ->
                        val answer = values.getJSONObject(index)
                        val custom = if (answer.isNull("custom")) "" else answer.optString("custom")
                        val selected = answer.getJSONArray("selected")
                        AgentQuestionAnswer((0 until selected.length()).map { selected.getInt(it) }.toSet(), custom.isNotBlank(), custom)
                    } }
                    _state.value = _state.value.copy(pendingInteraction = cached)
                    resolveQuestion(retry.getString("decision"), answers)
                    return@launch
                }
            }
            runCatching {
                val json = repository.pendingInteraction(_state.value.token, sessionId)
                json to json?.let { AgentQuestionInteraction.fromJson(it) }
            }.onSuccess { (json, question) ->
                    if (_state.value.sessionId != sessionId || _state.value.questionSubmitting) return@onSuccess
                    if (json != null) store.savePendingQuestion(json.toString())
                    else store.clearPendingQuestion()
                    _state.value = _state.value.copy(pendingInteraction = question)
                }
                .onFailure { failure ->
                    if (_state.value.sessionId == sessionId) _state.value = _state.value.copy(error = friendlyError(failure))
                }
        }
    }

    fun resolveQuestion(decision: String, answers: List<AgentQuestionAnswer> = emptyList()) {
        val current = _state.value
        val question = current.pendingInteraction ?: return
        if (current.loading || current.questionSubmitting || current.sessionId != question.sessionId) return
        if (decision == "answer" && (answers.size != question.questions.size || answers.zip(question.questions).any { !it.first.valid(it.second) })) return
        _state.value = current.copy(questionSubmitting = true, error = null)
        store.savePendingQuestionReply(org.json.JSONObject().put("question", question.toJson()).put("decision", decision)
            .put("answers", org.json.JSONArray().apply { answers.forEach { put(it.toJson()) } }).toString())
        viewModelScope.launch {
            runCatching { repository.resolveInteraction(current.token, question, decision, answers) }
                .onSuccess { resolution ->
                    val query = resolution.optString("resume_query").takeIf { it.isNotBlank() && it != "null" }
                    if (decision == "answer" && query != null) {
                        val requestId = resolution.getString("request_id")
                        val mode = resolution.optString("mode", question.mode)
                        // Save before clearing the question: process death after
                        // answering must still resume the same idempotent turn.
                        store.savePendingTurn(org.json.JSONObject().put("request_id", requestId)
                            .put("query", query).put("session_id", question.sessionId).put("mode", mode)
                            .put("model_tier", current.modelTier).put("attachments", org.json.JSONArray()).toString())
                        pendingTurns.addFirst(PendingTurn(query, emptyList(), question.sessionId, mode, current.modelTier, requestId))
                        if (_state.value.sessionId == question.sessionId) {
                            val summary = answers.zip(question.questions).joinToString("\n") { (answer, item) ->
                                val labels = answer.selected.sorted().map { item.options[it].label } + if (answer.customEnabled) listOf(answer.custom.trim()) else emptyList()
                                "${item.header}：${labels.joinToString("、")}"
                            }
                            _state.value = _state.value.copy(pendingInteraction = null, questionSubmitting = false,
                                messages = _state.value.messages + ChatMessage("app-user:$requestId", "user", summary),
                                loading = true, workStatus = "已收到回答，正在继续原任务")
                        }
                        store.clearPendingQuestion()
                        store.clearPendingQuestionReply()
                        ensureStreamWorker()
                    } else {
                        store.clearPendingQuestion()
                        store.clearPendingQuestionReply()
                        if (_state.value.sessionId == question.sessionId) _state.value = _state.value.copy(pendingInteraction = null, questionSubmitting = false)
                    }
                }
                .onFailure { failure ->
                    if (_state.value.sessionId == question.sessionId) _state.value = _state.value.copy(questionSubmitting = false, error = friendlyError(failure))
                }
        }
    }

    fun selectModelTier(tier: String) {
        if (tier in setOf("auto", "fast", "deep")) _state.value = _state.value.copy(modelTier = tier)
    }

    fun selectMode(mode: String) {
        if (mode !in setOf("query", "knowledge", "expert", "assistant")) return
        val current = _state.value
        if (current.mode == mode && current.sessionId != null) return
        current.sessionId?.let { modeSessionIds[current.mode] = it }
        _state.value = current.copy(pendingInteraction = null, questionSubmitting = false, mode = mode, sessionId = null, messages = emptyList(), draft = "", attachments = emptyList(), error = null, loading = true, workStatus = null, workStartedAtMs = null)
        val existingId = modeSessionIds[mode]
        if (existingId != null) {
            _state.value = _state.value.copy(loading = false)
            loadSession(SessionInfo(existingId, mode, "新对话"))
            return
        }
        viewModelScope.launch {
            runCatching { repository.createSession(current.token, mode) }
                .onSuccess { session ->
                    modeSessionIds[mode] = session.sessionId
                    _state.value = _state.value.copy(sessionId = session.sessionId, loading = false, sessions = listOf(session) + _state.value.sessions.filterNot { it.sessionId == session.sessionId })
                }
                .onFailure { _state.value = _state.value.copy(loading = false, error = "无法创建模式会话") }
        }
    }

    fun newConversation() {
        // Do not cancel an in-flight turn from the previous session. Its
        // stream continues to be persisted in the background and is ignored
        // by the new conversation UI until the user reopens that session.
        val current = _state.value
        _state.value = current.copy(pendingInteraction = null, questionSubmitting = false, sessionId = null, draft = "", messages = emptyList(), attachments = emptyList(), error = null, loading = false, workStatus = null, workStartedAtMs = null)
        viewModelScope.launch {
            runCatching { repository.createSession(current.token, current.mode) }
                .onSuccess { session ->
                    if (_state.value.sessionId == null && _state.value.messages.isEmpty()) {
                        _state.value = _state.value.copy(sessionId = session.sessionId)
                    }
                    modeSessionIds[current.mode] = session.sessionId
                    _state.value = _state.value.copy(sessions = listOf(session) + _state.value.sessions.filterNot { it.sessionId == session.sessionId })
                }
                .onFailure { _state.value = _state.value.copy(error = "已进入新对话，服务端会在首次发送时创建会话") }
        }
    }

    fun loadSession(session: SessionInfo) {
        val current = _state.value
        if (current.loading) return
        _state.value = current.copy(pendingInteraction = null, questionSubmitting = false, mode = session.mode.takeIf { it in setOf("query", "knowledge", "expert", "assistant") } ?: current.mode, sessionId = session.sessionId, draft = "", messages = emptyList(), attachments = emptyList(), loading = true, error = null, workStatus = null, workStartedAtMs = null)
        viewModelScope.launch {
            runCatching { repository.messages(current.token, session.sessionId) }
                .onSuccess { messages ->
                    if (_state.value.token != current.token || _state.value.sessionId != session.sessionId) return@onSuccess
                    _state.value = _state.value.copy(messages = messages, loading = false, pendingInteraction = null)
                    refreshPendingQuestion(session.sessionId)
                }
                .onFailure {
                    if (_state.value.token == current.token && _state.value.sessionId == session.sessionId)
                        _state.value = _state.value.copy(loading = false, error = friendlyError(it))
                }
        }
    }

    fun renameSession(session: SessionInfo, title: String) {
        val cleanTitle = title.trim()
        if (cleanTitle.isBlank()) return
        val current = _state.value
        viewModelScope.launch {
            runCatching { repository.renameSession(current.token, session.sessionId, cleanTitle) }
                .onSuccess {
                    _state.value = _state.value.copy(
                        sessions = _state.value.sessions.map { item ->
                            if (item.sessionId == session.sessionId) item.copy(title = cleanTitle) else item
                        },
                    )
                }
                .onFailure { failure ->
                    if (failure is ApiException && failure.statusCode == 401) logout("登录已过期，请重新登录")
                    else _state.value = _state.value.copy(error = friendlyError(failure))
                }
        }
    }

    fun deleteSession(session: SessionInfo) {
        val current = _state.value
        viewModelScope.launch {
            runCatching { repository.deleteSession(current.token, session.sessionId) }
                .onSuccess {
                    val remaining = _state.value.sessions.filterNot { it.sessionId == session.sessionId }
                    _state.value = _state.value.copy(
                        sessions = remaining,
                        sessionId = if (_state.value.sessionId == session.sessionId) null else _state.value.sessionId,
                        messages = if (_state.value.sessionId == session.sessionId) emptyList() else _state.value.messages,
                    )
                }
                .onFailure { failure ->
                    if (failure is ApiException && failure.statusCode == 401) logout("登录已过期，请重新登录")
                    else _state.value = _state.value.copy(error = friendlyError(failure))
                }
        }
    }

    fun login(accountId: String, secret: String) {
        viewModelScope.launch {
            _state.value = _state.value.copy(loading = true, error = null)
            runCatching { repository.login(accountId, secret) }
                .onSuccess { result ->
                    applyLoginResult(result)
                }
                .onFailure { _state.value = _state.value.copy(loading = false, error = friendlyError(it)) }
        }
    }

    /** 拉取公司账号登录的图形验证码；silent=true 时失败只降级隐藏入口，不弹错。 */
    fun refreshCompanyCaptcha(silent: Boolean = false) {
        val previous = _state.value.companyCaptcha?.captchaKey.orEmpty()
        viewModelScope.launch {
            runCatching { repository.companyCaptcha(previous) }
                .onSuccess { captcha ->
                    _state.value = _state.value.copy(companyCaptcha = captcha, companyLoginAvailable = true)
                }
                .onFailure {
                    _state.value = _state.value.copy(
                        companyCaptcha = null,
                        companyLoginAvailable = false,
                        error = if (!silent && _state.value.token.isBlank()) friendlyError(it) else _state.value.error,
                    )
                }
        }
    }

    fun companyLogin(username: String, password: String, verifyCode: String) {
        val captcha = _state.value.companyCaptcha
        if (captcha == null) {
            refreshCompanyCaptcha()
            return
        }
        if (_state.value.loading) return
        viewModelScope.launch {
            _state.value = _state.value.copy(loading = true, error = null)
            runCatching { repository.companyLogin(username, password, verifyCode, captcha.captchaKey) }
                .onSuccess { result -> applyLoginResult(result) }
                .onFailure { failure ->
                    _state.value = _state.value.copy(loading = false, error = friendlyError(failure))
                    // 验证码一次性，失败后自动换新
                    refreshCompanyCaptcha(silent = true)
                }
        }
    }

    /** 探测后端 OIDC 是否启用：client_id 为空或配置接口不可用时，登录页不提供平台授权页登录。 */
    fun checkCompanyOidcAvailability() {
        viewModelScope.launch {
            val available = runCatching { repository.oidcConfig().clientId.isNotBlank() }.getOrDefault(false)
            _state.value = _state.value.copy(companyOidcAvailable = available)
        }
    }

    fun startCompanyLogin(context: Context) {
        if (_state.value.loading) return
        viewModelScope.launch {
            _state.value = _state.value.copy(loading = true, error = null)
            runCatching {
                val config = repository.oidcConfig()
                val state = randomUrlToken(32)
                val verifier = randomUrlToken(32)
                store.savePendingOAuth(state, verifier)
                val challenge = Base64.encodeToString(
                    MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray(Charsets.US_ASCII)),
                    Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING,
                )
                val authorizationUri = Uri.parse(config.authorizationEndpoint).buildUpon()
                    .appendQueryParameter("response_type", "code")
                    .appendQueryParameter("client_id", config.clientId)
                    .appendQueryParameter("redirect_uri", config.redirectUri)
                    .appendQueryParameter("scope", config.scopes)
                    .appendQueryParameter("state", state)
                    .appendQueryParameter("code_challenge", challenge)
                    .appendQueryParameter("code_challenge_method", "S256")
                    .build()
                context.startActivity(Intent(Intent.ACTION_VIEW, authorizationUri))
            }.onFailure { failure ->
                store.clearPendingOAuth()
                _state.value = _state.value.copy(loading = false, error = friendlyError(failure))
            }.onSuccess {
                _state.value = _state.value.copy(loading = false)
            }
        }
    }

    fun handleCompanyOAuthCallback(uri: Uri) {
        val returnedState = uri.getQueryParameter("state").orEmpty()
        val expectedState = store.pendingOAuthState()
        val verifier = store.pendingOAuthVerifier()
        val code = uri.getQueryParameter("code").orEmpty()
        store.clearPendingOAuth()
        if (returnedState.isBlank() || expectedState.isBlank() || returnedState != expectedState) {
            _state.value = _state.value.copy(loading = false, error = "公司认证回调校验失败")
            return
        }
        val providerError = uri.getQueryParameter("error").orEmpty()
        if (providerError.isNotBlank() || code.isBlank() || verifier.isBlank()) {
            _state.value = _state.value.copy(loading = false, error = "公司认证未完成")
            return
        }
        viewModelScope.launch {
            _state.value = _state.value.copy(loading = true, error = null)
            runCatching {
                val config = repository.oidcConfig()
                repository.exchangeOidcCode(code, verifier, config.redirectUri)
            }.onSuccess { result -> applyLoginResult(result) }
                .onFailure { failure -> _state.value = _state.value.copy(loading = false, error = friendlyError(failure)) }
        }
    }

    fun refreshSession(showError: Boolean = true) {
        val refreshToken = store.refreshToken()
        if (refreshToken.isBlank()) {
            if (showError) _state.value = _state.value.copy(error = "登录已过期，请重新登录")
            return
        }
        viewModelScope.launch {
            _state.value = _state.value.copy(loading = true, error = if (showError) null else _state.value.error)
            runCatching { repository.refresh(refreshToken) }
                .onSuccess { result -> applyLoginResult(result) }
                .onFailure {
                    store.clear()
                    _state.value = AppUiState(
                        error = if (showError) "登录已过期，请重新登录" else null,
                        companyLoginAvailable = _state.value.companyLoginAvailable,
                        companyOidcAvailable = _state.value.companyOidcAvailable,
                    )
                }
        }
    }

    private fun applyExternalRefresh(result: LoginResult) {
        _state.update { current ->
            // Ignore results that arrive after a logout or an account switch.
            if (current.loggedIn && current.accountId == result.accountId) {
                current.copy(token = result.token, accountId = result.accountId, displayName = result.displayName)
            } else current
        }
    }

    /**
     * Access token that is safe to hand to a connection: refreshes when the
     * stored token is already expired or expires within the slack window, and
     * writes the result back to the UI state. The UI token can be hours past
     * expiry once the process has been cached in background — HTTP requests
     * self-heal via the authenticator, but the voice websocket does not, so
     * callers must ask here first. With [force] (used after an auth failure),
     * a failed refresh returns null instead of the rejected token.
     */
    suspend fun ensureFreshToken(force: Boolean = false): String? = tokenRefreshMutex.withLock {
        val current = _state.value.token
        val expiresAt = store.expiresAt() // seconds since epoch; 0 = unknown (legacy session)
        val nowSec = System.currentTimeMillis() / 1000L
        val stale = current.isBlank() || expiresAt in 1..(nowSec + TOKEN_EXPIRY_SLACK_SEC)
        if (!force && !stale) return current
        val refreshToken = store.refreshToken()
        if (refreshToken.isBlank()) return if (force) null else current.ifBlank { null }
        val refreshed = runCatching { repository.refresh(refreshToken) }.getOrNull()
        if (refreshed == null) {
            // Keep the session on a failed background refresh; only a forced
            // (post-auth-failure) refresh reports "no usable token".
            return if (force) null else current.ifBlank { null }
        }
        store.save(refreshed)
        _state.update { it.copy(token = refreshed.token, accountId = refreshed.accountId, displayName = refreshed.displayName) }
        refreshed.token
    }

    private fun applyLoginResult(result: LoginResult) {
        store.save(result)
        _state.value = AppUiState(result.token, result.accountId, result.displayName, loading = false)
        refreshSessions(selectExisting = false)
        refreshBroadcasts()
    }

    private fun randomUrlToken(size: Int): String = Base64.encodeToString(
        ByteArray(size).also { SecureRandom().nextBytes(it) },
        Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING,
    )

    fun registerPushDevice(deviceId: String) {
        val cid = deviceId.trim()
        val current = _state.value
        if (!current.loggedIn || cid.isBlank() || registeredPushCid == cid) return
        registeredPushCid = cid
        viewModelScope.launch {
            runCatching { repository.registerPushDevice(current.token, cid) }
                .onFailure { failure ->
                    // Push is optional during local development; keep chat
                    // usable when the provider has not been configured yet.
                    registeredPushCid = null
                    if (failure is ApiException && failure.statusCode == 401) {
                        logout("登录已过期，请重新登录")
                    }
                }
        }
    }

    fun send() {
        val current = _state.value
        if (current.pendingInteraction != null) {
            _state.value = current.copy(error = "请先回答对话中的问题，或取消本次问题")
            return
        }
        val query = current.draft.trim()
        if (query.isEmpty() || !current.loggedIn) return
        val userMessage = ChatMessage(
            id = UUID.randomUUID().toString(),
            kind = "user",
            content = query,
            attachments = current.attachments,
        )
        _state.value = current.copy(
            draft = "",
            loading = true,
            workStatus = defaultWorkStatus(current.mode),
            workStartedAtMs = android.os.SystemClock.elapsedRealtime(),
            error = null,
            attachments = emptyList(),
            messages = current.messages + userMessage,
        )
        pendingTurns.addLast(PendingTurn(query, current.attachments.toList(), current.sessionId, current.mode, current.modelTier))
        ensureStreamWorker()
    }

    /** Processes turns sequentially so rapid sends keep session history ordered. */
    private fun ensureStreamWorker() {
        if (streamJob?.isActive == true) return
        streamJob = viewModelScope.launch {
            while (pendingTurns.isNotEmpty() && _state.value.pendingInteraction == null) {
                runTurn(pendingTurns.removeFirst())
            }
            streamJob = null
            if (pendingTurns.isNotEmpty() && _state.value.pendingInteraction == null) {
                _state.value = _state.value.copy(loading = true)
                ensureStreamWorker()
            } else {
                _state.value = _state.value.copy(loading = false, workStatus = null, workStartedAtMs = null)
            }
        }
    }

    private suspend fun runTurn(turn: PendingTurn) {
        val current = _state.value
        var turnSessionId = turn.sessionId
        var thoughtId: String? = null
        var answerId: String? = null
        var outputAttachments: List<UploadedAttachment> = emptyList()
        val turnStartedAt = android.os.SystemClock.elapsedRealtime()
        // 首响时刻：第一个最终回答块到达的时间，用于"从输入到开始回答"口径
        var firstAnswerAtMs: Long? = null
        if (current.sessionId == turnSessionId) {
            _state.value = current.copy(workStatus = defaultWorkStatus(turn.mode), workStartedAtMs = turnStartedAt)
        }
        var toolCount = 0
        runCatching {
            repository.stream(current.token, turn.query, turnSessionId, turn.attachments, turn.mode, turn.modelTier, turn.requestId).collect { event ->
                if (event.type == "start") {
                    val session = runCatching { org.json.JSONObject(event.data).optString("session_id") }.getOrNull()
                    if (!session.isNullOrBlank() && turnSessionId == null) {
                        turnSessionId = session
                        val title = sessionTitleFromQuery(turn.query)
                        val knownSessions = _state.value.sessions.filterNot { it.sessionId == session }
                        if (_state.value.sessionId == null) {
                            _state.value = _state.value.copy(
                                sessionId = session,
                                sessions = listOf(SessionInfo(session, "assistant", title)) + knownSessions,
                            )
                        } else if (title.isNotBlank()) {
                            _state.value = _state.value.copy(
                                sessions = _state.value.sessions.map {
                                    if (it.sessionId == session && isPlaceholderSessionTitle(it.title, session)) it.copy(title = title) else it
                                },
                            )
                        }
                    }
                }
                // Continue consuming old-session events so the backend can
                // persist them, but never let them mutate the active session UI.
                if (_state.value.sessionId != turnSessionId) return@collect
                when (event.type) {
                    "interaction_required" -> {
                        val json = org.json.JSONObject(event.data)
                        if (json.optString("kind") == "structured_question") {
                            val interaction = runCatching { AgentQuestionInteraction.fromJson(json) }.getOrNull()
                            if (interaction == null) {
                                _state.value = _state.value.copy(error = "提问功能需要更新后端服务，请联系管理员部署并重启后重试", workStatus = null)
                            } else {
                                store.savePendingQuestion(json.toString())
                                _state.value = _state.value.copy(pendingInteraction = interaction, workStatus = "需要你的选择")
                            }
                        }
                    }
                    "reconnecting" -> updateWorkStatus("连接暂时中断，正在恢复后台任务")
                    "start" -> {
                        // Session selection is handled before this guard.
                    }
                    "thought" -> {
                        updateWorkStatus("正在梳理分析思路")
                        val data = runCatching { org.json.JSONObject(event.data) }.getOrNull()
                        val content = data?.optString("thought").orEmpty().trim()
                        // The backend may emit a progress-only thought event. Do not
                        // create a visible row until there is real reasoning text.
                        if (isVisibleThought(content)) {
                            thoughtId = thoughtId ?: UUID.randomUUID().toString()
                            upsertMessage(ChatMessage(thoughtId!!, "thought", content, expanded = false))
                        }
                    }
                    "thinking_delta" -> {
                        updateWorkStatus("正在梳理分析思路")
                        val data = runCatching { org.json.JSONObject(event.data) }.getOrNull()
                        val chunk = data?.optString("chunk").orEmpty()
                        if (chunk.trim().isNotEmpty()) {
                            thoughtId = thoughtId ?: UUID.randomUUID().toString()
                            if (_state.value.messages.none { it.id == thoughtId }) {
                                upsertMessage(ChatMessage(thoughtId!!, "thought", chunk, expanded = false))
                            } else {
                                updateMessage(thoughtId!!) { it.copy(content = it.content + chunk) }
                            }
                        }
                    }
                    "thinking_content" -> {
                        updateWorkStatus("正在梳理分析思路")
                        // The backend emits this aggregate form for providers
                        // that expose reasoning only when a thinking block closes.
                        // Merge it into the same mobile thought row used by deltas.
                        val data = runCatching { org.json.JSONObject(event.data) }.getOrNull()
                        val content = data?.optString("content").orEmpty().trim()
                        if (isVisibleThought(content)) {
                            thoughtId = thoughtId ?: UUID.randomUUID().toString()
                            val existing = _state.value.messages.firstOrNull { it.id == thoughtId }
                            if (existing == null) {
                                upsertMessage(ChatMessage(thoughtId!!, "thought", content, expanded = false))
                            } else if (content.length >= existing.content.length) {
                                updateMessage(thoughtId!!) { it.copy(content = content) }
                            }
                        }
                    }
                    "resources_changed" -> {
                        updateWorkStatus("正在整理任务成果")
                        val data = runCatching { org.json.JSONObject(event.data) }.getOrNull()
                        val incoming = data?.let { parseAttachments(it) }.orEmpty()
                        if (incoming.isNotEmpty()) {
                            outputAttachments = mergeAttachments(outputAttachments, incoming)
                            if (answerId != null) {
                                updateMessage(answerId!!) { it.copy(attachments = mergeAttachments(it.attachments, incoming)) }
                            }
                        }
                    }
                    // Tool calls/results are intentionally hidden in the mobile view.
                    "tool_use" -> {
                        toolCount += 1
                        val data = runCatching { org.json.JSONObject(event.data) }.getOrNull()
                        updateWorkStatus(workStatusForTool(data?.optString("tool_name").orEmpty()))
                    }
                    "tool_result" -> updateWorkStatus("已找到一批线索，正在继续核验")
                    "streaming_text" -> {
                        updateWorkStatus("正在组织最终回复")
                        val data = runCatching { org.json.JSONObject(event.data) }.getOrNull()
                        val chunk = data?.optString("chunk").orEmpty()
                        if (chunk.isNotEmpty()) {
                            if (firstAnswerAtMs == null) firstAnswerAtMs = android.os.SystemClock.elapsedRealtime()
                            answerId = answerId ?: UUID.randomUUID().toString()
                            if (_state.value.messages.none { it.id == answerId }) {
                                upsertMessage(ChatMessage(answerId!!, "assistant", chunk, streaming = true))
                            } else {
                                updateMessage(answerId!!) { it.copy(content = it.content + chunk, streaming = true) }
                            }
                        }
                        if (data?.optBoolean("is_complete") == true && answerId != null) {
                            updateMessage(answerId!!) { it.copy(streaming = false) }
                        }
                    }
                    "complete" -> {
                        _state.value = _state.value.copy(workStatus = null, workStartedAtMs = null)
                        val data = runCatching { org.json.JSONObject(event.data) }.getOrNull()
                        val answer = data?.optString("answer").orEmpty()
                        val incomingAttachments = mergeAttachments(outputAttachments, data?.let { parseAttachments(it) }.orEmpty())
                        if (answer.isNotBlank()) {
                            answerId = answerId ?: UUID.randomUUID().toString()
                            if (_state.value.messages.none { it.id == answerId }) {
                                upsertMessage(ChatMessage(answerId!!, "assistant", answer, incomingAttachments, streaming = false, durationMs = (firstAnswerAtMs ?: android.os.SystemClock.elapsedRealtime()) - turnStartedAt, toolCount = toolCount))
                            } else {
                                updateMessage(answerId!!) { it.copy(content = answer, attachments = if (incomingAttachments.isEmpty()) it.attachments else incomingAttachments, streaming = false, durationMs = (firstAnswerAtMs ?: android.os.SystemClock.elapsedRealtime()) - turnStartedAt, toolCount = toolCount) }
                            }
                        } else if (answerId != null) {
                            updateMessage(answerId!!) { it.copy(streaming = false) }
                        }
                        if (answer.isBlank() && incomingAttachments.isNotEmpty()) {
                            upsertMessage(ChatMessage(UUID.randomUUID().toString(), "assistant", "", incomingAttachments))
                        }
                        collapseThoughts()
                    }
                    "fatal_error", "incomplete", "interrupted" -> {
                        _state.value = _state.value.copy(workStatus = null, workStartedAtMs = null)
                        val data = runCatching { org.json.JSONObject(event.data) }.getOrNull()
                        val error = data?.optString("error").orEmpty()
                            .ifBlank { data?.optString("reason").orEmpty() }
                            .ifBlank { data?.optString("message").orEmpty() }
                        if (error.isNotBlank()) upsertMessage(ChatMessage(UUID.randomUUID().toString(), "error", error))
                        collapseThoughts()
                    }
                }
            }
        }.onFailure { failure ->
            if (failure is kotlinx.coroutines.CancellationException) throw failure
            if (failure is ApiException && failure.statusCode == 401) {
                logout("登录已过期，请重新登录")
            } else if (_state.value.sessionId == turnSessionId) {
                _state.value = _state.value.copy(error = friendlyError(failure))
            }
        }
        if (answerId != null && _state.value.sessionId == turnSessionId) updateMessage(answerId!!) { it.copy(streaming = false) }
        if (_state.value.sessionId == turnSessionId) {
            _state.value = _state.value.copy(workStatus = null, workStartedAtMs = null)
        }
    }

    private fun updateWorkStatus(status: String) {
        val current = _state.value
        if (current.workStatus != status) _state.value = current.copy(workStatus = status)
    }

    private fun upsertMessage(message: ChatMessage) {
        val current = _state.value
        val index = current.messages.indexOfFirst { it.id == message.id }
        _state.value = if (index < 0) current.copy(messages = current.messages + message) else {
            val updated = current.messages.toMutableList()
            updated[index] = message
            current.copy(messages = updated)
        }
    }

    private fun updateMessage(id: String, transform: (ChatMessage) -> ChatMessage) {
        val current = _state.value
        val index = current.messages.indexOfFirst { it.id == id }
        if (index < 0) return
        val updated = current.messages.toMutableList()
        updated[index] = transform(updated[index])
        _state.value = current.copy(messages = updated)
    }

    private fun collapseThoughts() {
        val current = _state.value
        _state.value = current.copy(messages = current.messages.map { if (it.kind == "thought") it.copy(expanded = false) else it })
    }

    private fun parseAttachments(data: org.json.JSONObject): List<UploadedAttachment> {
        val result = linkedMapOf<String, UploadedAttachment>()
        fun collect(array: org.json.JSONArray?) {
            if (array == null) return
            for (index in 0 until array.length()) {
                val item = array.optJSONObject(index) ?: continue
                val attachment = UploadedAttachment.fromJson(item)
                if (attachment.fileId.isNotBlank() || attachment.url.isNotBlank()) {
                    result[attachment.fileId.ifBlank { attachment.url }] = attachment
                }
            }
        }
        collect(data.optJSONArray("attachments"))
        collect(data.optJSONArray("files"))
        collect(data.optJSONArray("resources"))
        data.optJSONObject("result")?.let { nested ->
            collect(nested.optJSONArray("attachments"))
            collect(nested.optJSONArray("files"))
            collect(nested.optJSONArray("resources"))
        }
        return result.values.toList()
    }

    private fun mergeAttachments(first: List<UploadedAttachment>, second: List<UploadedAttachment>): List<UploadedAttachment> {
        val merged = linkedMapOf<String, UploadedAttachment>()
        (first + second).forEach { item ->
            val key = item.fileId.ifBlank { item.url }.ifBlank { item.filename }
            if (key.isNotBlank()) merged[key] = item
        }
        return merged.values.toList()
    }

    fun toggleThought(id: String) = updateMessage(id) { it.copy(expanded = !it.expanded) }

    fun toggleAttachment(attachment: UploadedAttachment) {
        val id = attachment.fileId
        val current = _state.value
        val expanded = current.expandedAttachments.toMutableSet()
        if (!expanded.add(id)) {
            expanded.remove(id)
            _state.value = current.copy(expandedAttachments = expanded)
            return
        }
        _state.value = current.copy(expandedAttachments = expanded)
        loadAttachmentPreview(attachment)
    }

    fun loadAttachmentPreview(attachment: UploadedAttachment) {
        val id = attachment.fileId
        val current = _state.value
        if (current.attachmentPreviews[id]?.loading == true || current.attachmentPreviews[id]?.text != null || current.attachmentPreviews[id]?.imageBytes != null || current.attachmentPreviews[id]?.pdfBytes != null) return
        _state.value = current.copy(
            attachmentPreviews = current.attachmentPreviews + (id to AttachmentPreview(loading = true)),
        )
        viewModelScope.launch {
            val previewAttachment = if (isInteractiveChart(attachment)) attachment else
                attachment.previewUrl?.let { attachment.copy(url = it) } ?: attachment
            runCatching { repository.download(current.token, previewAttachment) }
                .onSuccess { bytes ->
                    val isImage = isImageAttachment(attachment)
                    val isPdf = attachment.previewUrl?.contains("pdf", ignoreCase = true) == true ||
                        attachment.previewMimeType.equals("application/pdf", ignoreCase = true) ||
                        attachment.mimeType.equals("application/pdf", ignoreCase = true) ||
                        attachment.filename.substringAfterLast('.', "").equals("pdf", ignoreCase = true)
                    val extension = attachment.filename.substringAfterLast('.', "").lowercase()
                    val isText = attachment.mimeType.startsWith("text/") ||
                        attachment.mimeType.contains("json") ||
                        extension in setOf("txt", "md", "markdown", "qmd", "csv", "json", "html", "htm", "xml", "log")
                    val text = if (!isImage && isText) {
                        val decoded = bytes.toString(Charsets.UTF_8)
                        if (isInteractiveChart(attachment)) decoded else decoded.take(12000)
                    } else null
                    _state.value = _state.value.copy(attachmentPreviews = _state.value.attachmentPreviews + (id to AttachmentPreview(text = text, imageBytes = if (isImage) bytes else null, pdfBytes = if (!isImage && isPdf) bytes else null)))
                }
                .onFailure { failure ->
                    _state.value = _state.value.copy(attachmentPreviews = _state.value.attachmentPreviews + (id to AttachmentPreview(error = friendlyError(failure))))
                }
        }
    }

    fun downloadAttachment(context: Context, attachment: UploadedAttachment, onComplete: (Boolean) -> Unit = {}) {
        val current = _state.value
        viewModelScope.launch {
            val result = runCatching {
                val bytes = repository.download(current.token, attachment.copy(url = attachment.downloadUrl ?: attachment.url))
                withContext(Dispatchers.IO) {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        val values = ContentValues().apply {
                            put(MediaStore.Downloads.DISPLAY_NAME, attachment.filename)
                            put(MediaStore.Downloads.MIME_TYPE, attachment.mimeType)
                            put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/许昌环境Agent")
                        }
                        val uri = context.contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                            ?: error("无法创建下载文件")
                        runCatching { context.contentResolver.openOutputStream(uri)?.use { it.write(bytes) } }
                            .onFailure { context.contentResolver.delete(uri, null, null) }
                            .getOrThrow()
                    } else {
                        val directory = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
                        directory.mkdirs()
                        File(directory, attachment.filename).writeBytes(bytes)
                    }
                }
            }
            onComplete(result.isSuccess)
        }
    }

    suspend fun reportDownloadFormats(executionId: String): List<UploadedAttachment> =
        repository.reportDownloadFormats(_state.value.token, executionId)

    fun downloadPreview(context: Context, attachment: UploadedAttachment, bytes: ByteArray, onComplete: (Boolean) -> Unit = {}) {
        val filename = if (attachment.filename.substringAfterLast('.', "").equals("pdf", ignoreCase = true)) {
            attachment.filename
        } else {
            attachment.filename.substringBeforeLast('.', attachment.filename) + ".pdf"
        }
        viewModelScope.launch {
            val result = runCatching {
                withContext(Dispatchers.IO) {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        val values = ContentValues().apply {
                            put(MediaStore.Downloads.DISPLAY_NAME, filename)
                            put(MediaStore.Downloads.MIME_TYPE, "application/pdf")
                            put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/许昌环境Agent")
                        }
                        val uri = context.contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                            ?: error("无法创建下载文件")
                        runCatching { context.contentResolver.openOutputStream(uri)?.use { it.write(bytes) } }
                            .onFailure { context.contentResolver.delete(uri, null, null) }
                            .getOrThrow()
                    } else {
                        val directory = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
                        directory.mkdirs()
                        File(directory, filename).writeBytes(bytes)
                    }
                }
            }
            onComplete(result.isSuccess)
        }
    }

    fun cancel() {
        val current = _state.value
        val session = current.sessionId
        pendingTurns.removeAll { it.sessionId == session }
        // Update the UI before the cancellation request so the stop button
        // responds immediately even if the gateway takes time to acknowledge.
        _state.value = current.copy(loading = false, workStatus = null, workStartedAtMs = null)
        if (session == null) return
        streamJob?.cancel()
        streamJob = null
        viewModelScope.launch {
            runCatching { repository.cancel(current.token, session) }
                .onSuccess { store.clearPendingTurn() }
                .onFailure { if (it is ApiException && it.statusCode == 401) logout("登录已过期，请重新登录") }
        }
    }

    fun steer() {
        val current = _state.value
        val session = current.sessionId
        val message = current.draft.trim()
        if (!current.loading || session.isNullOrBlank() || message.isBlank()) return
        _state.value = current.copy(draft = "", error = null)
        viewModelScope.launch {
            runCatching { repository.steer(current.token, session, message) }
                .onFailure { failure ->
                    if (failure is ApiException && failure.statusCode == 401) logout("登录已过期，请重新登录")
                    else _state.value = _state.value.copy(error = friendlyError(failure))
                }
        }
    }

    fun transcribe(file: File) {
        val current = _state.value
        viewModelScope.launch {
            _state.value = current.copy(loading = true, error = null)
            runCatching { repository.transcribe(current.token, file) }
                .onSuccess { text -> _state.value = _state.value.copy(draft = text, loading = false) }
                .onFailure { failure ->
                    if (failure is ApiException && failure.statusCode == 401) logout("登录已过期，请重新登录")
                    else _state.value = _state.value.copy(loading = false, error = friendlyError(failure))
                }
        }
    }

    fun uploadAttachment(context: Context, uri: Uri) {
        val current = _state.value
        val sessionId = current.sessionId ?: run {
            _state.value = current.copy(error = "请等待会话创建完成后上传文件")
            return
        }
        viewModelScope.launch {
            _state.value = _state.value.copy(error = null)
            runCatching {
                val resolver = context.contentResolver
                val filename = resolver.query(uri, null, null, null, null)?.use { cursor ->
                    val index = cursor.getColumnIndex(android.provider.OpenableColumns.DISPLAY_NAME)
                    if (index >= 0 && cursor.moveToFirst()) cursor.getString(index) else null
                } ?: "attachment"
                val mimeType = resolver.getType(uri) ?: "application/octet-stream"
                val file = File(context.cacheDir, "upload-${System.currentTimeMillis()}-${filename.replace(Regex("[^A-Za-z0-9._-]"), "_")}")
                resolver.openInputStream(uri).use { input ->
                    requireNotNull(input) { "无法读取文件" }
                    file.outputStream().use { output -> input.copyTo(output) }
                }
                try {
                    repository.upload(current.token, file, filename, mimeType, sessionId, current.mode)
                } finally {
                    file.delete()
                }
            }.onSuccess { attachment ->
                if (_state.value.token != current.token || _state.value.sessionId != sessionId) return@onSuccess
                _state.value = _state.value.copy(attachments = _state.value.attachments + attachment)
            }.onFailure { failure ->
                if (_state.value.token != current.token || _state.value.sessionId != sessionId) return@onFailure
                if (failure is ApiException && failure.statusCode == 401) logout("登录已过期，请重新登录")
                else _state.value = _state.value.copy(error = friendlyError(failure))
            }
        }
    }

    fun removeAttachment(attachment: UploadedAttachment) {
        val current = _state.value
        _state.value = current.copy(
            attachments = current.attachments.filterNot { it.fileId == attachment.fileId },
            attachmentPreviews = current.attachmentPreviews - attachment.fileId,
        )
        if (attachment.fileId.isBlank()) return
        viewModelScope.launch {
            runCatching { repository.deleteUpload(current.token, attachment.fileId) }
                .onFailure { failure ->
                    if (failure is ApiException && failure.statusCode == 401) {
                        logout("登录已过期，请重新登录")
                    }
                }
        }
    }

    fun logout(message: String? = null) {
        val current = _state.value
        val cid = registeredPushCid
        if (current.loggedIn && !cid.isNullOrBlank()) {
            viewModelScope.launch {
                runCatching { repository.unregisterPushDevice(current.token, cid) }
            }
        }
        registeredPushCid = null
        streamJob?.cancel(); streamJob = null
        store.clear()
        _state.value = AppUiState(
            error = message,
            companyLoginAvailable = current.companyLoginAvailable,
            companyOidcAvailable = current.companyOidcAvailable,
        )
    }

    fun refreshBroadcasts(reset: Boolean = true) {
        val token = _state.value.token
        if (token.isBlank()) return
        if (_state.value.broadcastLoading || _state.value.broadcastLoadingMore) return
        viewModelScope.launch {
            val current = _state.value
            _state.value = current.copy(
                broadcastLoading = reset,
                broadcastError = null,
            )
            runCatching { repository.broadcasts(token, limit = BROADCAST_PAGE_SIZE) }
                .onSuccess { inbox ->
                    val messages = if (reset) inbox.messages else mergeBroadcastMessages(inbox.messages, current.broadcastMessages)
                    _state.value = _state.value.copy(
                        broadcastMessages = messages,
                        unreadBroadcastCount = inbox.unreadCount,
                        broadcastLoading = false,
                        broadcastNextCursor = if (reset) inbox.nextCursor else current.broadcastNextCursor ?: inbox.nextCursor,
                        broadcastHasMore = if (reset) inbox.hasMore else current.broadcastHasMore || inbox.hasMore,
                    )
                }
                .onFailure { failure ->
                    if (failure is ApiException && failure.statusCode == 401) logout("登录已过期，请重新登录")
                    else _state.value = _state.value.copy(broadcastLoading = false, broadcastError = friendlyError(failure))
                }
        }
    }

    fun openBroadcasts() {
        refreshBroadcasts(reset = true)
    }

    fun loadSharedConversations(search: String = _state.value.sharedSearch) {
        val token = _state.value.token
        if (token.isBlank()) return
        if (_state.value.sharedLoading) return
        viewModelScope.launch {
            _state.value = _state.value.copy(sharedLoading = true, sharedError = null, sharedSearch = search)
            runCatching { repository.sharedConversations(token, search = search) }
                .onSuccess { list ->
                    _state.value = _state.value.copy(sharedConversations = list, sharedLoading = false)
                }
                .onFailure { failure ->
                    _state.value = _state.value.copy(sharedLoading = false, sharedError = friendlyError(failure))
                }
        }
    }

    fun openSharedConversation(shareId: String) {
        val token = _state.value.token
        if (token.isBlank()) return
        viewModelScope.launch {
            _state.value = _state.value.copy(sharedLoading = true, sharedError = null)
            runCatching { repository.sharedConversation(token, shareId) }
                .onSuccess { detail ->
                    _state.value = _state.value.copy(sharedDetail = detail, sharedLoading = false)
                }
                .onFailure { failure ->
                    _state.value = _state.value.copy(sharedLoading = false, sharedError = friendlyError(failure))
                }
        }
    }

    fun closeSharedConversation() {
        _state.value = _state.value.copy(sharedDetail = null)
    }

    /** Share one of the App sessions to the board; onError carries a user-facing message. */
    fun shareSessionToBoard(sessionId: String, onDone: (Boolean, String?) -> Unit) {
        val token = _state.value.token
        if (token.isBlank()) return
        if (_state.value.sharedLoading) return
        viewModelScope.launch {
            _state.value = _state.value.copy(sharedLoading = true)
            runCatching { repository.createSharedConversation(token, sessionId) }
                .onSuccess {
                    _state.value = _state.value.copy(sharedLoading = false)
                    loadSharedConversations(search = "")
                    onDone(true, null)
                }
                .onFailure { failure ->
                    _state.value = _state.value.copy(sharedLoading = false)
                    onDone(false, friendlyError(failure))
                }
        }
    }

    fun loadMoreBroadcasts() {
        val current = _state.value
        val token = current.token
        val cursor = current.broadcastNextCursor
        if (token.isBlank() || cursor.isNullOrBlank() || !current.broadcastHasMore || current.broadcastLoading || current.broadcastLoadingMore) return
        viewModelScope.launch {
            _state.value = _state.value.copy(broadcastLoadingMore = true)
            runCatching { repository.broadcasts(token, limit = BROADCAST_PAGE_SIZE, before = cursor) }
                .onSuccess { inbox ->
                    _state.value = _state.value.copy(
                        broadcastMessages = mergeBroadcastMessages(_state.value.broadcastMessages, inbox.messages),
                        broadcastNextCursor = inbox.nextCursor,
                        broadcastHasMore = inbox.hasMore,
                        broadcastLoadingMore = false,
                    )
                }
                .onFailure { failure ->
                    _state.value = _state.value.copy(broadcastLoadingMore = false, broadcastError = friendlyError(failure))
                }
        }
    }

    fun markAllBroadcastsRead() {
        val unread = _state.value.unreadBroadcastCount
        if (unread == 0) return
        viewModelScope.launch {
            runCatching { repository.markAllBroadcastsRead(_state.value.token) }
                .onSuccess {
                    _state.value = _state.value.copy(
                        unreadBroadcastCount = 0,
                        broadcastMessages = _state.value.broadcastMessages.map { it.copy(read = true) },
                    )
                }
        }
    }

    fun markBroadcastRead(message: BroadcastMessage) {
        if (message.read) return
        val token = _state.value.token
        viewModelScope.launch {
            runCatching { repository.markBroadcastRead(token, message.messageId) }
                .onSuccess {
                    _state.value = _state.value.copy(
                        broadcastMessages = _state.value.broadcastMessages.map { item ->
                            if (item.messageId == message.messageId) item.copy(read = true) else item
                        },
                        unreadBroadcastCount = (_state.value.unreadBroadcastCount - 1).coerceAtLeast(0),
                    )
                }
        }
    }

    fun deleteBroadcast(message: BroadcastMessage) {
        val token = _state.value.token
        if (token.isBlank()) return
        viewModelScope.launch {
            runCatching { repository.deleteBroadcast(token, message.messageId) }
                .onSuccess {
                    _state.value = _state.value.copy(
                        broadcastMessages = _state.value.broadcastMessages.filterNot { it.messageId == message.messageId },
                        unreadBroadcastCount = if (message.read) _state.value.unreadBroadcastCount else (_state.value.unreadBroadcastCount - 1).coerceAtLeast(0),
                    )
                }
                .onFailure { failure ->
                    if (failure is ApiException && failure.statusCode == 401) logout("登录已过期，请重新登录")
                    else _state.value = _state.value.copy(broadcastError = friendlyError(failure))
                }
        }
    }

    fun refreshReports(reportType: String? = null) {
        val token = _state.value.token
        if (token.isBlank() || _state.value.reportLoading) return
        viewModelScope.launch {
            _state.value = _state.value.copy(reportLoading = true, reportError = null)
            runCatching { repository.reports(token, reportType = reportType) }
                .onSuccess { inbox -> _state.value = _state.value.copy(reportResults = inbox.reports, reportUnreadCount = inbox.unreadCount, reportLoading = false) }
                .onFailure { _state.value = _state.value.copy(reportLoading = false, reportError = friendlyError(it)) }
        }
    }

    private var taskQueryJob: Job? = null
    fun queryTaskResults(taskId: String, page: Int = 1, start: String = "", end: String = "", station: String = "", pollutant: String = "") {
        taskQueryJob?.cancel()
        taskQueryJob = viewModelScope.launch {
            _state.value = _state.value.copy(taskResultsLoading = true, taskError = null, taskResults = emptyList(), taskFacets = org.json.JSONObject())
            try {
                val data = repository.taskResults(_state.value.token, taskId, page, start, end, station, pollutant)
                val values = data.optJSONArray("results") ?: org.json.JSONArray()
                _state.value = _state.value.copy(taskResults = (0 until values.length()).mapNotNull { values.optJSONObject(it) }, taskPage = page, taskTotal = data.optInt("total"), taskTotalPages = data.optInt("total_pages"), taskResultsLoading = false)
                val facets = repository.taskFacets(_state.value.token, taskId)
                _state.value = _state.value.copy(taskFacets = facets)
            } catch (e: kotlinx.coroutines.CancellationException) { throw e }
            catch (e: Exception) { _state.value = _state.value.copy(taskResultsLoading = false, taskError = friendlyError(e)) }
        }
    }

    fun refreshScheduledTasks() {
        viewModelScope.launch {
            _state.value = _state.value.copy(scheduledTasksLoading = true, taskError = null)
            runCatching { repository.scheduledTasks(_state.value.token) }
                .onSuccess { _state.value = _state.value.copy(scheduledTasks = it, scheduledTasksLoading = false) }
                .onFailure { _state.value = _state.value.copy(scheduledTasksLoading = false, taskError = friendlyError(it)) }
        }
    }

    fun markReportRead(report: ReportResult) {
        if (report.read) return
        viewModelScope.launch {
            runCatching { repository.markReportRead(_state.value.token, report.reportId) }
                .onSuccess { _state.value = _state.value.copy(reportResults = _state.value.reportResults.map { if (it.reportId == report.reportId) it.copy(read = true) else it }, reportUnreadCount = (_state.value.reportUnreadCount - 1).coerceAtLeast(0)) }
        }
    }

    fun deleteReport(report: ReportResult) {
        viewModelScope.launch {
            runCatching { repository.deleteReport(_state.value.token, report.reportId) }
                .onSuccess { _state.value = _state.value.copy(reportResults = _state.value.reportResults.filterNot { it.reportId == report.reportId }) }
        }
    }

    fun refreshSessions(selectExisting: Boolean = true) {
        val token = _state.value.token
        if (token.isBlank()) return
        viewModelScope.launch {
            runCatching { repository.sessions(token, limit = SESSION_PAGE_SIZE, offset = 0) }
                .onSuccess { sessions ->
                    val rawConversationSessions = sessions.filterNot {
                        it.sessionId.startsWith("broadcast_session_")
                    }
                    // Older sessions may have no persisted title and are returned
                    // as “新对话”. Derive a stable display title from the first
                    // user message, matching the Web conversation list behavior.
                    val conversationSessions = rawConversationSessions.map { session ->
                        if (!isPlaceholderSessionTitle(session.title, session.sessionId)) session
                        else {
                            val firstUser = runCatching { repository.messages(token, session.sessionId) }
                                .getOrNull().orEmpty().firstOrNull { it.kind == "user" && it.content.isNotBlank() }
                            firstUser?.let { session.copy(title = sessionTitleFromQuery(it.content)) } ?: session
                        }
                    }
                    val current = _state.value
                    if (conversationSessions.isEmpty() || !selectExisting) {
                        _state.value = current.copy(sessions = emptyList(), sessionsHasMore = false, sessionId = null, loading = false)
                        if (!selectExisting) {
                            _state.value = current.copy(sessions = conversationSessions, sessionsHasMore = sessions.size >= SESSION_PAGE_SIZE, sessionId = null, messages = emptyList(), loading = false)
                        }
                        return@onSuccess
                    }

                    // A newly-created session can be listed before the last
                    // conversation and contain no messages yet. Restore the
                    // newest session with real content so startup never lands
                    // on an empty composer while history is available.
                    if (current.messages.isEmpty()) {
                        _state.value = current.copy(
                            sessions = conversationSessions,
                            sessionsHasMore = sessions.size >= SESSION_PAGE_SIZE,
                            sessionId = null,
                            loading = true,
                        )
                        var selectedSession: SessionInfo? = null
                        var restoredMessages: List<ChatMessage> = emptyList()
                        var lastFailure: Throwable? = null
                        for (candidate in conversationSessions) {
                            val result = runCatching { repository.messages(token, candidate.sessionId) }
                            result.onFailure { lastFailure = it }
                            val messages = result.getOrNull().orEmpty()
                            if (messages.isNotEmpty()) {
                                selectedSession = candidate
                                restoredMessages = messages
                                break
                            }
                        }
                        val selected = selectedSession ?: conversationSessions.first()
                        _state.value = _state.value.copy(
                            sessions = conversationSessions,
                            sessionsHasMore = sessions.size >= SESSION_PAGE_SIZE,
                            sessionId = selected.sessionId,
                            messages = restoredMessages,
                            loading = false,
                            error = if (selectedSession == null && restoredMessages.isEmpty() && lastFailure != null) friendlyError(lastFailure!!) else null,
                        )
                    } else {
                        _state.value = current.copy(
                            sessions = conversationSessions,
                            sessionsHasMore = sessions.size >= SESSION_PAGE_SIZE,
                            sessionId = current.sessionId ?: conversationSessions.first().sessionId,
                            loading = false,
                        )
                    }
                }
                .onFailure { if (it is ApiException && it.statusCode == 401) logout("登录已过期，请重新登录") }
        }
    }

    fun loadMoreSessions() {
        val current = _state.value
        if (!current.sessionsHasMore || current.sessionsLoadingMore || current.token.isBlank()) return
        viewModelScope.launch {
            _state.value = _state.value.copy(sessionsLoadingMore = true)
            runCatching { repository.sessions(current.token, limit = SESSION_PAGE_SIZE, offset = current.sessions.size) }
                .onSuccess { sessions ->
                    val additional = sessions.filterNot { it.sessionId.startsWith("broadcast_session_") }.map { session ->
                        if (!isPlaceholderSessionTitle(session.title, session.sessionId)) session else {
                            val firstUser = runCatching { repository.messages(current.token, session.sessionId) }.getOrNull().orEmpty().firstOrNull { it.kind == "user" && it.content.isNotBlank() }
                            firstUser?.let { session.copy(title = sessionTitleFromQuery(it.content)) } ?: session
                        }
                    }
                    val merged = (_state.value.sessions + additional).distinctBy { it.sessionId }
                    _state.value = _state.value.copy(
                        sessions = merged,
                        sessionsHasMore = sessions.size >= SESSION_PAGE_SIZE,
                        sessionsLoadingMore = false,
                    )
                }
                .onFailure { failure ->
                    _state.value = _state.value.copy(sessionsLoadingMore = false, error = friendlyError(failure))
                }
        }
    }

    private fun mergeBroadcastMessages(first: List<BroadcastMessage>, second: List<BroadcastMessage>): List<BroadcastMessage> {
        return (first + second).distinctBy { it.messageId }
    }

    companion object {
        private const val BROADCAST_PAGE_SIZE = 30
        private const val SESSION_PAGE_SIZE = 30
        const val TOKEN_EXPIRY_SLACK_SEC = 60L
    }

    private fun friendlyError(error: Throwable): String = error.message?.ifBlank { "请求失败，请稍后重试" } ?: "请求失败，请稍后重试"

    private fun sessionTitleFromQuery(query: String): String {
        val cleanQuery = query.trim().replace(Regex("\\s+"), " ")
        return cleanQuery.take(80) + if (cleanQuery.length > 80) "…" else ""
    }

    private fun isPlaceholderSessionTitle(title: String, sessionId: String): Boolean {
        val cleanTitle = title.trim()
        return cleanTitle.isBlank() || cleanTitle == "新对话" || cleanTitle == "新会话" || cleanTitle == sessionId || cleanTitle.startsWith("session_")
    }
}

