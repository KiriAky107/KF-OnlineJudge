import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { registerUi } from './plugins/ui'
import App from './App.vue'
import { router } from './router'
import 'element-plus/theme-chalk/dark/css-vars.css'
import './styles/base.css'
import './styles/blueprint.css'

import { initLocale } from './i18n'
import { initSiteBranding } from './composables/useSiteBranding'
import { initSiteTheme } from './composables/useSiteTheme'

initLocale()
initSiteBranding()
initSiteTheme()
const app = createApp(App)
registerUi(app)
app.use(createPinia()).use(router).mount('#app')
