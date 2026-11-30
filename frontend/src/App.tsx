import React, { useState, useEffect } from 'react';
import { LanguageProvider } from './context/LanguageContext';
import { SiteConfigProvider, useSiteConfig } from './context/SiteConfigContext';
import { Header } from './components/Header';
import { Footer } from './components/Footer';
import { HomeView } from './views/HomeView';
import { ArticlesView } from './views/ArticlesView';
import { ToolView } from './views/ToolView';
import { AdminView } from './views/AdminView';
import { PipelineV2GuideView } from './views/PipelineV2GuideView';
import { AboutView } from './views/AboutView';
import { MacroBreakdownResponse, Article } from './types';

export type AppTab = 'home' | 'articles' | 'tool' | 'admin' | 'guide' | 'about';

const TAB_PATHS: Record<AppTab, string> = {
  home: '/',
  articles: '/reading-room',
  tool: '/indicating-room',
  admin: '/admin',
  guide: '/pipeline-v2',
  about: '/about',
};

function tabFromPath(pathname: string, hostname: string): AppTab {
  const path = pathname.toLowerCase();
  const host = hostname.toLowerCase();
  if (host.startsWith('admin.') || path === '/admin' || path.startsWith('/admin/')) {
    return 'admin';
  }
  if (path === '/reading-room' || path === '/articles') {
    return 'articles';
  }
  if (path === '/pipeline-v2') {
    return 'guide';
  }
  if (path === '/about') {
    return 'about';
  }
  if (
    path === '/indicating-room' ||
    path === '/tool' ||
    path === '/analysis-room' ||
    path === '/co-scientist-lab'
  ) {
    return 'tool';
  }
  return 'home';
}

export const AppContent: React.FC = () => {
  // Support standalone admin subdomain and every route served by the backend.
  const initialTab = tabFromPath(window.location.pathname, window.location.hostname);
  const { error: siteConfigError } = useSiteConfig();

  const [currentTab, setCurrentTab] = useState<AppTab>(initialTab);

  // State for data handoff from Section II to Section III
  const [importedBaseData, setImportedBaseData] = useState<{
    breakdown: MacroBreakdownResponse;
    article: Article;
  } | null>(null);

  // Keep the SPA tab and the browser URL in sync for deep links and back/forward.
  useEffect(() => {
    const handlePopState = () => {
      setCurrentTab(tabFromPath(window.location.pathname, window.location.hostname));
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);

  const handleTabChange = (tab: AppTab) => {
    setCurrentTab(tab);
    const nextPath = TAB_PATHS[tab];
    if (window.location.pathname !== nextPath) {
      window.history.pushState({ tab }, '', nextPath);
    }
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handleHandoffToTool = (breakdown: MacroBreakdownResponse, article: Article) => {
    setImportedBaseData({ breakdown, article });
    setCurrentTab('tool');
    if (window.location.pathname !== TAB_PATHS.tool) {
      window.history.pushState({ tab: 'tool' }, '', TAB_PATHS.tool);
    }
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const handleClearImportedData = () => {
    setImportedBaseData(null);
  };

  const headerTab: 'home' | 'articles' | 'tool' | 'admin' =
    currentTab === 'guide' ? 'tool' : currentTab === 'about' ? 'home' : currentTab;

  return (
    <div className="min-h-screen flex flex-col bg-white text-brand-dark antialiased">
      <Header currentTab={headerTab} setCurrentTab={handleTabChange} />

      {siteConfigError && (
        <div className="bg-red-50 border-b border-red-200 text-red-800 text-xs font-mono px-4 py-2 text-center">
          Không tải được cấu hình hiển thị từ máy chủ: {siteConfigError}
        </div>
      )}

      <main className="flex-1">
        {currentTab === 'home' && (
          <HomeView
            onNavigateTab={handleTabChange}
            onHandoffToTool={handleHandoffToTool}
          />
        )}

        {currentTab === 'articles' && (
          <ArticlesView
            onHandoffToTool={handleHandoffToTool}
            onNavigateTab={handleTabChange}
          />
        )}

        {currentTab === 'tool' && (
          <ToolView
            importedBaseData={importedBaseData}
            onClearImportedData={handleClearImportedData}
          />
        )}

        {currentTab === 'guide' && (
          <PipelineV2GuideView onOpenTool={() => handleTabChange('tool')} />
        )}

        {currentTab === 'about' && <AboutView />}

        {currentTab === 'admin' && (
          <AdminView />
        )}
      </main>

      <Footer onNavigateTab={handleTabChange} />
    </div>
  );
};

export const App: React.FC = () => {
  return (
    <LanguageProvider>
      <SiteConfigProvider>
        <AppContent />
      </SiteConfigProvider>
    </LanguageProvider>
  );
};

export default App;
