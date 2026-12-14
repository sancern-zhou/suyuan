export function createProjectConfig(value) {
  const modules = new Set(value.modules)
  const features = Object.freeze({ ...value.frontend.features })
  const agentModeIds = Object.freeze([...(value.frontend.agentModes || [])])
  const defaultAgentMode = value.frontend.defaultAgentMode || agentModeIds[0] || 'assistant'
  const agentModeOverrides = Object.freeze(Object.fromEntries(
    Object.entries(value.frontend.agentModeOverrides || {}).map(([mode, override]) => [
      mode,
      Object.freeze({
        ...override,
        tags: override.tags ? Object.freeze([...override.tags]) : override.tags,
        iconPaths: override.iconPaths ? Object.freeze([...override.iconPaths]) : override.iconPaths,
        welcome: override.welcome
          ? Object.freeze({
              ...override.welcome,
              features: override.welcome.features
                ? Object.freeze([...override.welcome.features])
                : override.welcome.features
            })
          : override.welcome
      })
    ])
  ))
  const coordinator = value.frontend.coordinator
    ? Object.freeze({
        ...value.frontend.coordinator,
        quickPrompts: Object.freeze([...(value.frontend.coordinator.quickPrompts || [])]),
        attentionTaskIds: Object.freeze([...(value.frontend.coordinator.attentionTaskIds || [])]),
        routes: Object.freeze([...(value.frontend.coordinator.routes || [])]),
        workspaceBlocks: Object.freeze([...(value.frontend.coordinator.workspaceBlocks || [])])
      })
    : null
  const agentSceneOverrides = Object.freeze(Object.fromEntries(
    Object.entries(value.frontend.agentSceneOverrides || {}).map(([scene, override]) => [
      scene,
      Object.freeze({
        ...(override.name === undefined ? {} : { name: override.name }),
        ...(override.description === undefined ? {} : { description: override.description }),
        modeIds: Object.freeze([...(override.modeIds || [])])
      })
    ])
  ))
  const rawPlatformGuide = value.frontend.platformGuide
  const platformGuide = rawPlatformGuide
    ? Object.freeze({
        intro: rawPlatformGuide.intro || '',
        modeMotto: rawPlatformGuide.modeMotto || '',
        modeGroups: Object.freeze((rawPlatformGuide.modeGroups || []).map(group => Object.freeze({
          scene: group.scene,
          sceneName: group.sceneName || '',
          modes: Object.freeze((group.modes || []).map(mode => Object.freeze({ ...mode })))
        }))),
        usageModes: Object.freeze((rawPlatformGuide.usageModes || []).map(mode => Object.freeze({ ...mode }))),
        dataGroups: Object.freeze((rawPlatformGuide.dataGroups || []).map(group => Object.freeze({
          title: group.title,
          rows: Object.freeze((group.rows || []).map(row => Object.freeze({ ...row })))
        }))),
        notices: Object.freeze([...(rawPlatformGuide.notices || [])])
      })
    : null
  return Object.freeze({
    schemaVersion: value.schemaVersion,
    project: value.project,
    modules: Object.freeze([...modules]),
    theme: value.frontend.theme,
    brandName: value.frontend.brandName ?? '风清气智',
    brandLink: value.frontend.brandLink || null,
    assistantName: value.frontend.assistantName || '助手',
    defaultModelTier: value.frontend.defaultModelTier || 'flash',
    // 登录后默认直接进入助手模式聊天页（跳过智能体平台门户）；仅项目声明开启时生效。
    assistantLanding: value.frontend.assistantLanding === true,
    features,
    agentModeIds,
    defaultAgentMode,
    workbenchModes: Object.freeze([...(value.frontend.workbenchModes || [])]),
    steerableFollowupModes: Object.freeze([...(value.frontend.steerableFollowupModes || [])]),
    agentModeOverrides,
    agentSceneOverrides,
    agentPlatformLayout: value.frontend.agentPlatformLayout || 'scenes',
    coordinator,
    agentScenes: Object.freeze([...(value.frontend.agentScenes || [])]),
    sidebarAgentModes: Object.freeze([...(value.frontend.sidebarAgentModes || ['query'])]),
    platformGuide,
    hasModule: moduleId => modules.has(moduleId),
    hasFeature: featureId => features[featureId] === true,
    isFeatureEnabled: (featureId, defaultValue = false) => (
      features[featureId] === undefined ? defaultValue : features[featureId] === true
    )
  })
}


const injected = typeof __SUYUAN_PROJECT_CONFIG__ === 'undefined'
  ? {
      schemaVersion: 1,
      project: 'default',
      modules: ['core', 'legacy'],
      frontend: {
        theme: 'default',
        brandName: '风清气智',
      features: {},
      agentModes: ['assistant', 'ppt', 'expert', 'query', 'knowledge', 'report', 'board', 'ops'],
      defaultAgentMode: 'assistant',
      assistantLanding: false,
        agentModeOverrides: {},
        agentSceneOverrides: {},
        agentPlatformLayout: 'scenes',
        coordinator: null,
        agentScenes: [],
        sidebarAgentModes: ['query'],
        workbenchModes: [],
        platformGuide: null
      }
    }
  : __SUYUAN_PROJECT_CONFIG__


export const projectConfig = createProjectConfig(injected)

export function resolveProjectDefaultAgentMode(config = projectConfig, validModeIds = []) {
  const allowedModes = validModeIds.length > 0 ? new Set(validModeIds) : null
  const projectModeIds = Array.isArray(config?.agentModeIds) ? config.agentModeIds : []
  const candidates = [config?.defaultAgentMode, projectModeIds[0], 'assistant']

  return candidates.find(mode => (
    typeof mode === 'string' &&
    (!allowedModes || allowedModes.has(mode)) &&
    (projectModeIds.length === 0 || projectModeIds.includes(mode))
  )) || 'assistant'
}

export function isProjectAgentMode(mode, config = projectConfig, validModeIds = []) {
  if (typeof mode !== 'string') return false
  if (validModeIds.length > 0 && !validModeIds.includes(mode)) return false

  const projectModeIds = Array.isArray(config?.agentModeIds) ? config.agentModeIds : []
  return projectModeIds.length === 0 || projectModeIds.includes(mode)
}
