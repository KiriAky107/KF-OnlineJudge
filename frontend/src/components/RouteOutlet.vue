<template>
  <RouterView v-slot="{ Component, route }">
    <div
      v-if="Component"
      :key="
        route.name === 'problem-workspace'
          ? JSON.stringify([route.path, route.query.contest_key])
          : route.path
      "
      class="route-view"
    >
      <component :is="Component" />
    </div>
  </RouterView>
</template>
