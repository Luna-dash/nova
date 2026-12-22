import '@fontsource-variable/plus-jakarta-sans';
import '@fontsource-variable/newsreader/opsz.css';
import '@fontsource-variable/newsreader/opsz-italic.css';
import '@fontsource-variable/instrument-sans';
import '@fontsource/jetbrains-mono/400.css';
import '@fontsource/jetbrains-mono/600.css';
import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import './style.css';
import { applyAppearance, applyTheme, readAppearance, readTheme } from './theme';
import { applyReadingPreferences, readReadingPreferences } from './readingPreferences';
applyTheme(readTheme());
applyAppearance(readAppearance());
applyReadingPreferences(readReadingPreferences());
createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>);

import './styles/motion.css';
import './styles/new-session.css';
