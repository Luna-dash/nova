import '@fontsource-variable/newsreader/opsz.css';
import '@fontsource-variable/newsreader/opsz-italic.css';
import '@fontsource-variable/instrument-sans';
import '@fontsource/jetbrains-mono/400.css';
import '@fontsource/jetbrains-mono/600.css';
import React from 'react';
import { createRoot } from 'react-dom/client';
import '../style.css';
import '../styles/motion.css';
import '../styles/new-session.css';
import { PreviewApp } from './PreviewApp';
import { applyPreviewDomState, parsePreviewParams } from './types';

const initialState = parsePreviewParams(
  typeof window !== 'undefined' ? window.location.search : '',
);
applyPreviewDomState(initialState);

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <PreviewApp initialState={initialState} />
  </React.StrictMode>,
);
