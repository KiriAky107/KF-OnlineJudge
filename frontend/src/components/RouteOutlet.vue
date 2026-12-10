<template>
  <RouterView v-slot="{ Component, route }">
    <div v-if="Component" :key="route.meta.viewKey ?? route.path" class="route-view">
      <component :is="Component" />
    </div>
  </RouterView>
</template>
