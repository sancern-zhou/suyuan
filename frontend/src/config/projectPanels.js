import panels from '#project-management'
import { filterSidebarModules } from '@/components/sidebarProjectModules.js'
import { projectConfig } from './projectConfig.js'

export const projectPanels = filterSidebarModules(panels, projectConfig.hasModule, projectConfig.hasFeature)
