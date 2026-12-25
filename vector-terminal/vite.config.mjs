import { defineConfig } from 'vite';

export default defineConfig({
  publicDir: false,
  define: { 'process.env.NODE_ENV': JSON.stringify('production') },
  build: {
    outDir: 'src/generated',
    emptyOutDir: false,
    lib: {
      entry: 'tasks/Tasks.tsx',
      formats: ['iife'],
      name: 'VectorTasks',
      fileName: () => 'tasks.js',
    },
  },
});
