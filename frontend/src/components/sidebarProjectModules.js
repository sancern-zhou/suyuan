export function filterSidebarModules(modules, hasModule, hasFeature = () => false) {
  return modules.filter(item => {
    if (item.requiredModule && !hasModule(item.requiredModule)) return false
    // 功能开关用于"代码在共享层、只对个别项目启用"的入口（见 project.yaml frontend.features）。
    if (item.requiredFeature && !hasFeature(item.requiredFeature)) return false
    return true
  })
}
