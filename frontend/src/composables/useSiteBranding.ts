import { ref } from 'vue'
import { api } from '../api/client'

export const siteName = ref('KF OnlineJudge')

export async function loadSiteBranding() {
  const { data } = await api.GET('/api/v1/site/branding')
  if (data) siteName.value = data.site_name
}
