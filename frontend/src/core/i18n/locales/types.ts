import type { LucideIcon } from "lucide-react";

export interface Translations {
  // 元语言a
  locale: {
    localName: string;
  };

  extensions: {
    title: string;
    navigation: string;
    search: string;
    loading: string;
    pageLoading: string;
    unavailable: string;
    retry: string;
    reload: string;
    reloadAll: string;
    all: string;
    notInstalled: string;
    enabledManaged: string;
    disabledManaged: string;
    deploymentHint: string;
    moduleUnavailable: string;
    noResults: string;
    catalogEntry: string;
    catalogHint: string;
    installationGuide: string;
    catalog: Record<
      | "workflows"
      | "reportSections"
      | "agentTeams"
      | "bookmarks"
      | "context"
      | "classify"
      | "screening"
      | "retrieval"
      | "knowledge"
      | "knowledgeManagement"
      | "knowledgePlatform"
      | "weknora"
      | "lightrag"
      | "example",
      { title: string; description: string }
    >;
    pageUnavailable: string;
    pageUnavailableHint: string;
    viewAll: string;
    viewFailed: string;
    actionFailed: string;
    view: (name: string) => string;
    open: (name: string) => string;
  };

  dataSources: {
    title: string;
    search: string;
    adminOnly: string;
    loadFailed: string;
    addConnection: string;
    connectionType: string;
    verifyConnection: string;
    saveConnection: string;
    verifyAndAdd: string;
    verifying: string;
    addFailed: string;
    added: string;
    systemConnectionHint: string;
    systemConnectionVerified: string;
    systemConnectionSaved: string;
    verificationFailed: string;
    noSavedConnections: string;
    name: string;
    host: string;
    port: string;
    database: string;
    schema: string;
    organizationView: string;
    personnelView: string;
    username: string;
    password: string;
    transportEncryption: string;
    system: string;
    settingsHint: string;
    accountPermissions: string;
    selectAccount: string;
    searchCompanies: string;
    includeDescendants: string;
    noCompanyResults: string;
    inactive: string;
    grantsHint: string;
    grantsSaved: string;
    grantsSaveFailed: string;
    chosenCompanies: string;
  };
  capabilities: {
    toolsAndIntegrations: string;
    icon: {
      title: string;
      upload: string;
      change: string;
      reset: string;
      hint: string;
      singleServer: string;
      errors: { type: string; size: string; invalid: string };
    };
    directory: {
      categories: {
        office: string;
        knowledge: string;
        research: string;
        business: string;
        development: string;
        custom: string;
      };
      hints: {
        office: string;
        knowledge: string;
        research: string;
        business: string;
        development: string;
        custom: string;
      };
      connected: string;
      native: string;
      guide: string;
      candidate: string;
      view: string;
      allCategories: string;
      source: string;
      setup: string;
      notice: string;
      configured: string;
      nativeHint: string;
      guideHint: string;
      unknownStatus: string;
      notConnected: string;
    };
    integrationSkills: string;
    sharedSkills: string;
    title: string;
    description: string;
    plugins: string;
    skills: string;
    searchPlugins: string;
    searchSkills: string;
    allPlugins: string;
    installed: string;
    enabled: string;
    disabled: string;
    configure: string;
    details: string;
    addPlugin: string;
    builtin: string;
    community: string;
    custom: string;
    allSkills: string;
    availablePlugins: string;
    availableSkills: string;
    pluginHint: string;
    skillHint: string;
    noResults: string;
    larkName: string;
    larkDescription: string;
    larkTag: string;
    connect: string;
    notInstalled: string;
    mcpDescription: string;
    mcpLabel: string;
    pluginSettings: string;
    communityTitle: string;
    communityDescription: string;
    skillEnabled: string;
    manage: string;
  };

  // Common
  common: {
    home: string;
    settings: string;
    delete: string;
    edit: string;
    rename: string;
    renameFailed: string;
    share: string;
    openInNewWindow: string;
    close: string;
    more: string;
    search: string;
    loadMore: string;
    showingOf: (loaded: number, total: number) => string;
    download: string;
    thinking: string;
    artifacts: string;
    public: string;
    custom: string;
    notAvailableInDemoMode: string;
    loading: string;
    error: string;
    version: string;
    lastUpdated: string;
    code: string;
    preview: string;
    cancel: string;
    save: string;
    install: string;
    create: string;
    import: string;
    export: string;
    exportAsMarkdown: string;
    exportAsJSON: string;
    exportSuccess: string;
    exportFailed: string;
    regenerate: string;
    editAndRerun: string;
    updateAndRerun: string;
    editRerunWarning: string;
    branch: string;
    showArtifacts: string;
    browser: string;
    showBrowser: string;
  };

  browserStream: {
    connecting: string;
    disconnected: string;
    handshakeTimeout: string;
    connectionFailed: string;
  };

  skillUsage: {
    used: string;
    title: string;
    name: string;
    description: string;
    builtIn: string;
    custom: string;
    integration: string;
    legacy: string;
    copy: string;
    partial: string;
  };

  runDuration: {
    reasoning: string;
    working: string;
    completedIn: (duration: string) => string;
    description: string;
    lessThanSecond: string;
    hours: (value: number) => string;
    minutes: (value: number) => string;
    seconds: (value: number) => string;
    separator: string;
  };

  home: {
    docs: string;
    blog: string;
    openMenu: string;
    starOnGitHub: string;
    onThisPage: string;
    backToTop: string;
    lastUpdated: string;
    openSource: string;
    license: string;
    searchDocs: string;
    searchDocsLabel: string;
    searchNoResults: string;
    searchLoadFailed: string;
    searchLoading: string;
  };

  // Welcome
  welcome: {
    greeting: string;
    description: string;
    createYourOwnSkill: string;
    createYourOwnSkillDescription: string;
  };

  // Clipboard
  clipboard: {
    copyToClipboard: string;
    copiedToClipboard: string;
    failedToCopyToClipboard: string;
    linkCopied: string;
  };

  artifactEditing: {
    unsaved: string;
    saving: string;
    saved: string;
    exit: string;
    discard: string;
    discardChanges: string;
    conflict: string;
    conflictShort: string;
    runInProgress: string;
    saveFailed: string;
  };

  artifactPreview: {
    loadingPreview: string;
    resourcesUnavailable: string;
    limited: (previewSize: string, totalSize?: string) => string;
    loadFullFile: string;
    loadingFullFile: string;
    previewFailed: string;
    viewSource: string;
    missingTarget: string;
  };

  artifactTable: {
    title: string;
    header: string;
    column: (index: number) => string;
    total: (count: number) => string;
    sample: (count: number) => string;
    range: (start: number, end: number, limited: boolean) => string;
    columnsLimited: string;
    uneven: string;
    empty: string;
    incomplete: string;
    failed: string;
    retry: string;
    previous: string;
    next: string;
    cell: (row: number, column: number) => string;
    cellValue: string;
    missing: string;
    savedVersion: string;
  };

  artifactArchive: {
    downloadCurrent: (count: number) => string;
    currentVersionNotice: string;
    downloadFailed: string;
  };

  modelPicker: {
    title: string;
    favorites: string;
    otherModels: string;
    noModels: string;
    favoriteModel: (displayName: string, name: string) => string;
    sessionOnly: string;
  };

  // Citations
  citations: {
    viewKnowledgeSource: (title: string) => string;
    sourcePages: (pages: string) => string;
    retrievedExcerpt: string;
    excerptTruncated: string;
    sourceUnavailable: string;
    knowledgeSourcesSummary: (count: number) => string;
    sourcesSummary: (count: number) => string;
    citeCount: (count: number) => string;
    copyReference: (title: string) => string;
    copiedReference: (title: string) => string;
  };

  // 工作空间变化
  workspaceChanges: {
    title: string;
    editedTitle: (count: number) => string;
    badge: (count: number, additions: number, deletions: number) => string;
    viewChanges: string;
    created: string;
    modified: string;
    deleted: string;
    openFile: string;
    loading: string;
    noChanges: string;
    diffUnavailable: string;
    binaryUnavailable: string;
    largeUnavailable: string;
    sensitiveUnavailable: string;
    truncatedUnavailable: string;
    symlinkUnavailable: string;
    truncatedSummary: string;
  };

  // 输入框
  inputBox: {
    mentionPicker: string;
    mentionSearch: string;
    mentionSkills: string;
    mentionFiles: string;
    mentionExtensions: string;
    mentionExtensionsLimit: string;
    mentionConversations: string;
    mentionUpload: string;
    mentionEmpty: string;
    mentionLoadMore: string;
    mentionLoading: string;
    mentionFailed: string;
    mentionRetry: string;
    mentionAttaching: string;
    mentionAttachFailed: string;
    mentionMultipleSkills: string;
    mentionNoProject: string;
    mentionUnavailable: string;
    mentionClose: string;

    placeholder: string;
    disclaimer: string;
    createSkillPrompt: string;
    addAttachments: string;
    referenceConversations: string;
    referenceConversationsSearch: string;
    referenceConversationsEmpty: string;
    referenceConversationsLimit: (max: number) => string;
    referenceConversationsRemove: (title: string) => string;
    referencedConversations: string;
    removeProjectAttachment: string;
    inputPolish: string;
    inputPolishing: string;
    inputPolishNoChanges: string;
    inputPolishFailed: string;
    inputPolishUndo: string;
    inputPolishCancel: string;
    voiceInputStartLabel: string;
    voiceInputStopLabel: string;
    voiceInputStart: string;
    voiceInputStop: string;
    voiceInputListening: string;
    voiceInputUnsupported: string;
    voiceInputPermissionDenied: string;
    voiceInputMicrophoneUnavailable: string;
    voiceInputUnsupportedLanguage: string;
    voiceInputNetworkError: string;
    voiceInputNoSpeech: string;
    voiceInputFailed: string;
    mode: string;
    flashMode: string;
    flashModeDescription: string;
    reasoningMode: string;
    reasoningModeDescription: string;
    proMode: string;
    proModeDescription: string;
    ultraMode: string;
    ultraModeDescription: string;
    reasoningEffort: string;
    reasoningEffortMinimal: string;
    reasoningEffortMinimalDescription: string;
    reasoningEffortLow: string;
    reasoningEffortLowDescription: string;
    reasoningEffortMedium: string;
    reasoningEffortMediumDescription: string;
    reasoningEffortHigh: string;
    reasoningEffortHighDescription: string;
    reasoningEffortXhigh: string;
    reasoningEffortXhighDescription: string;
    reasoningEffortMax: string;
    reasoningEffortMaxDescription: string;
    surpriseMe: string;
    surpriseMePrompt: string;
    followupLoading: string;
    followupConfirmTitle: string;
    followupConfirmDescription: string;
    followupConfirmAppend: string;
    followupConfirmReplace: string;
    suggestionPlaceholderRequired: string;
    goalCommandDescription: string;
    compactCommandDescription: string;
    goalLabel: string;
    goalContinuing: string;
    goalContinuationTooltip: string;
    goalSet: string;
    goalCleared: string;
    goalNone: string;
    goalActive: string;
    goalFailed: string;
    goalTooLong: string;
    goalLengthCounter: string;
    goalBar: {
      regionLabel: string;
      inProgress: string;
      stopped: string;
      waitingForYou: string;
      waiting: string;
      paused: string;
      autoContinuedOnce: string;
      autoContinuedMany: string;
      details: string;
      hideDetails: string;
      noteLabel: string;
      codeLabel: string;
      assumptionTooltip: string;
      announce: string;
      editLocked: string;
      busy: string;
      next: {
        limit: string;
        autoOff: string;
        noProgress: string;
        tokenCapped: string;
        loopCapped: string;
        recursionCapped: string;
        missingEvidence: string;
        runFailed: string;
        needsInputCard: string;
        needsInputReply: string;
        external: string;
        unchecked: string;
        unknown: string;
        paused: string;
      };
      /** 为何一次检查失败，没有它的芯片的"Couldn't检查目标". */
      uncheckedReasons: {
        evaluatorFailed: string;
        noDurableEndOfTurn: string;
        threadChanged: string;
      };
    };
    compactSuccess: string;
    compactSkipped: string;
    compactFailed: string;
    suggestions: {
      suggestion: string;
      prompt: string;
      icon: LucideIcon;
    }[];
    suggestionsCreate: (
      | {
          suggestion: string;
          prompt: string;
          icon: LucideIcon;
        }
      | {
          type: "separator";
        }
    )[];
    pleaseWaitStreaming: string;
    stopStreamingUnavailable: string;
    startTurnUnavailable: string;
  };

  // Sidebar
  sidebar: {
    recentChats: string;
    newChat: string;
    chats: string;
    demoChats: string;
    agents: string;
    scheduledTasks: string;
    handbook: string;
    agentsDisabledTooltip: string;
    channels: string;
  };
  // 侧边栏项目部分
  projects: {
    title: string;
    newProject: string;
    namePlaceholder: string;
    moveToProject: string;
    moveToProjectHint: string;
    removeFromProject: string;
    archive: string;
    restore: string;
    deleteProject: string;
    deleteProjectConfirm: string;
    archived: string;
    empty: string;
    newChat: string;
    // 运行时国家和行动
    create: string;
    createFailed: string;
    moveFailed: string;
    archiveFailed: string;
    restoreFailed: string;
    deleteFailed: string;
    switchToGrouped: string;
    switchToFlat: string;
    // 项目页
    threads: string;
    threadsLoadFailed: string;
    untitled: string;
    settings: string;
    notFound: string;
    projectUnavailable: string;
    // 项目页——文件/指令分页(第二阶段)
    documents: string;
    documentsEmptyTitle: string;
    documentsEmptyHint: string;
    instructions: string;
    instructionsPlaceholder: string;
    instructionsByteCount: (used: number, max: number) => string;
    instructionsTooLong: (max: number) => string;
    instructionsSaved: string;
    instructionsSaveFailed: string;
    // 项目页-文件制表架(第二阶段文件节选E)
    documentsShelf: string;
    documentsShelfHint: string;
    uploadDocuments: string;
    uploadingDocuments: string;
    uploadDocumentFailed: string;
    documentFromThread: (threadName: string, kind: string) => string;
    documentKindUpload: string;
    documentKindOutput: string;
    attachToThread: string;
    attachDialogTitle: string;
    attachDialogHint: string;
    attachNoThreads: string;
    attachFailed: string;
    attachedToThread: (name: string) => string;
    moveDocumentToTrash: string;
    moveDocumentToTrashTitle: string;
    moveDocumentToTrashConfirm: (name: string, days: number) => string;
    deleteDocumentFailed: string;
    contentMissing: string;
    previewUnsupported: string;
    archivedDocumentsBanner: string;
    conversationFiles: string;
    conversationFilesEmpty: string;
    threadFilesTruncated: (count: number) => string;
    threadFilesBrowseInThread: string;
    saveToProject: string;
    saveToProjectFailed: string;
    savedToProject: (name: string) => string;
    shelfNameLabel: string;
    viewTrash: string;
    documentsLoadFailed: string;
    threadFilesLoadFailed: string;
    interimMemoryNotice: string;
  };

  // 回收站视图( 项目第二阶段)
  trash: {
    title: string;
    empty: string;
    loadFailed: string;
    retry: string;
    originProject: (projectName: string) => string;
    unknownProject: string;
    retentionLeft: (days: number) => string;
    restore: string;
    restoreFailed: string;
    restoredToast: (name: string) => string;
    restoreMergedToast: (name: string) => string;
    restoreConflict: string;
    restorePickProjectTitle: string;
    restorePickProjectHint: string;
    deletePermanently: string;
    deletePermanentlyTitle: string;
    deletePermanentlyConfirm: (name: string) => string;
    purgeFailed: string;
    emptyTrash: string;
    emptyTrashTitle: string;
    emptyTrashConfirm: (count: number) => string;
    emptyTrashFailed: string;
  };

  // 定制代理聊天的知识范围
  knowledge: {
    scope: {
      title: string;
      description: string;
      buttonAll: string;
      buttonDisabled: string;
      buttonDatasets: (datasets: number) => string;
      buttonDatasetsAndDocuments: (
        datasets: number,
        documents: number,
      ) => string;
      allDatasets: string;
      selectedDatasets: string;
      disabled: string;
      allDocuments: string;
      selectedDocuments: string;
      searchDatasets: string;
      searchDocuments: string;
      selectedCount: (count: number) => string;
      files: string;
      notSearchable: string;
      loadFailed: string;
      selectionInvalid: string;
      previous: string;
      next: string;
      agentUnavailable: string;
      apply: string;
      historyAll: string;
      historyDisabled: string;
      historySelected: (datasets: number, documents: number) => string;
    };
  };

  // 线程扫描 MCP 背景任务
  backgroundTasks: {
    label: string;
    title: string;
    description: string;
    active: string;
    recent: string;
    empty: string;
    emptyHint: string;
    loadFailed: string;
    retry: string;
    cancel: string;
    cancelling: string;
    cancelFailed: string;
    cancellationRetrying: (attempt: number) => string;
    notificationRetrying: (attempt: number) => string;
    notificationStopped: string;
    trackingDegraded: string;
    viewDetails: string;
    hideDetails: string;
    detailsFailed: string;
    result: string;
    resultArtifact: string;
    inputRequired: string;
    inputUnavailable: string;
    lastPollError: string;
    created: (time: string) => string;
    updated: (time: string) => string;
    status: {
      submitted: string;
      working: string;
      inputRequired: string;
      completed: string;
      failed: string;
      cancelled: string;
    };
  };

  subagentBatches: {
    label: string;
    title: string;
    description: string;
    workerUnavailable: string;
    empty: string;
    emptyHint: string;
    loadFailed: string;
    active: string;
    recent: string;
    pause: string;
    resume: string;
    cancel: string;
    retryItem: string;
    exportResults: string;
    viewResult: string;
    resultTitle: string;
    resultDescription: string;
    report: string;
    evidence: string;
    noEvidence: string;
    acceptance: string;
    noReport: string;
    loadResultFailed: string;
    truncated: string;
    omittedEvidence: (count: number) => string;
    pagesLabel: string;
    viewItems: string;
    hideItems: string;
    itemsFailed: string;
    progress: (completed: number, total: number) => string;
    limits: (live: number, running: number) => string;
    status: {
      queued: string;
      running: string;
      paused: string;
      completed: string;
      failed: string;
      cancelled: string;
    };
  };

  // 排定的任务
  scheduledTasks: {
    scheduleType: { cron: string; once: string; interval: string };
    preset: {
      label: string;
      hourly: string;
      daily: string;
      weekly: string;
      monthly: string;
      custom: string;
    };
    fields: {
      minute: string;
      time: string;
      weekday: string;
      dayOfMonth: string;
      cron: string;
      cronPlaceholder: string;
      runAt: string;
      invalidRunAt: string;
      timezone: string;
      intervalAmount: string;
      intervalUnit: string;
      intervalUnitSeconds: string;
      intervalUnitMinutes: string;
      intervalUnitHours: string;
      intervalMinHint: string;
    };
    weekdays: {
      mon: string;
      tue: string;
      wed: string;
      thu: string;
      fri: string;
      sat: string;
      sun: string;
    };
    preview: string;
    cronHelp: string;
    create: {
      agent: string;
      leadAgent: string;
    };
    search: { clear: string; noResults: string };
    page: {
      description: string;
      descriptionNoChat: string;
      newTask: string;
      tabs: { all: string; active: string; paused: string; finished: string };
      tabsLabel: string;
      search: string;
      emptyTitle: string;
      emptyBody: string;
      emptyBodyNoChat: string;
      threadFilter: string;
      showAll: string;
      schedulerOffTitle: string;
      schedulerOffBody: string;
      createBlocked: string;
      unavailableTitle: string;
      unavailableBody: string;
      selectHint: string;
      tabCount: string;
      loading: string;
      taskNotInChat: string;
    };
    time: {
      today: string;
      tomorrow: string;
      yesterday: string;
      yourTime: string;
    };
    /** 与 `time` 相同，用于中刑(英语中小写). */
    timeInline: {
      today: string;
      tomorrow: string;
      yesterday: string;
      yourTime: string;
    };
    list: {
      next: string;
      pausedByAgentOn: string;
      autoPausedLine: string;
      finishedLimit: string;
      finishedEnd: string;
      runningNow: string;
    };
    detail: {
      agent: string;
      runsCount: string;
      runsCountOne: string;
      noRuns: string;
      loadFailed: string;
      runs: string;
      stopsWhen: string;
      does: string;
      goal: string;
      notes: string;
      history: string;
      next: string;
      firstRun: string;
      notWhilePaused: string;
      ifResumed: string;
      noMoreRuns: string;
      showAll: string;
      showLess: string;
      createdInChat: string;
      openChat: string;
      contextFresh: string;
      contextReuse: string;
      copyTaskId: string;
      copied: string;
      moreActions: string;
      agentLine: string;
    };
    stop: {
      pausesItself: string;
      reached: string;
      noRule: string;
      afterRuns: string;
      atTime: string;
      capRuns: string;
      capRunsUsed: string;
      capEnd: string;
      capBoth: string;
      trialsDontCount: string;
      autoPauseRule: string;
      goalTooltip: string;
    };
    notice: {
      pausedByAgentTitle: string;
      pausedByAgentBody: string;
      seeThatRun: string;
      autoPausedTitle: string;
      autoPausedBody: string;
      editGoal: string;
      openLatestRun: string;
      resumeAnyway: string;
      limitTitle: string;
      limitBodyRuns: string;
      limitBodyEnd: string;
      endTitle: string;
      extendLimit: string;
      onceFinished: string;
      onceFailed: string;
    };
    renew: {
      title: string;
      bodyRuns: string;
      bodyEnd: string;
      removeCap: string;
      removeCapBlocked: string;
      submit: string;
    };
    notificationGroup: {
      savedUnavailable: string;
      clearSaved: string;
      bind: string;
      bindWecom: string;
      bindQq: string;
      name: string;
      nameHint: string;
      refresh: string;
      bindInstructions: string;
      generating: string;
      bindFailed: string;
      command: string;
      expiresAt: string;
      copy: string;
      copied: string;
      copyFailed: string;
      newCode: string;
      close: string;
      label: string;
      detailLabel: string;
      none: string;
      personalHint: string;
      emptyHint: string;
      loading: string;
      unavailable: string;
      unavailableHint: string;
      unnamed: string;
      unnamedHint: string;
      loadFailed: string;
    };
    form: {
      createTitle: string;
      editTitle: string;
      title: string;
      instructions: string;
      instructionsHint: string;
      stopCondition: string;
      stopConditionHint: string;
      goal: string;
      goalHint: string;
      goalNeedsFresh: string;
      maxRuns: string;
      maxRunsHint: string;
      endAt: string;
      invalidEndAt: string;
      labelWithZone: string;
      contextLabel: string;
      clear: string;
      frequentNeedsCap: string;
      schedule: string;
      agent: string;
      advanced: string;
      contextFresh: string;
      contextReuse: string;
      chatId: string;
      reuseNoticeTitle: string;
      reuseNoticeDescription: string;
      create: string;
      save: string;
      required: string;
      endAtPassed: string;
      copySuffix: string;
    };
    actions: {
      edit: string;
      pause: string;
      resume: string;
      runNow: string;
      duplicate: string;
      delete: string;
      openTask: string;
      openChat: string;
      busyRunning: string;
      busyQueued: string;
      busyQueuedPaused: string;
      alreadyQueued: string;
      deleteTitle: string;
      deleteBody: string;
    };
    feedback: {
      created: string;
      saved: string;
      paused: string;
      resumed: string;
      resumedNoTime: string;
      deleted: string;
      trialStarted: string;
      trialQueued: string;
      alreadyQueued: string;
    };
    errors: {
      create: string;
      update: string;
      pause: string;
      resume: string;
      trigger: string;
      delete: string;
      withReason: string;
    };
    status: {
      enabled: string;
      paused: string;
      running: string;
      completed: string;
      failed: string;
      cancelled: string;
      pausedByAgent: string;
      autoPaused: string;
      deleted: string;
    };
    history: {
      navigation: string;
      newer: string;
      older: string;
      latest: string;
      page: string;
      paused: string;
      loading: string;
      loadFailed: string;
      retry: string;
      runNumber: string;
      tokens: string;
      continuations: string;
      details: string;
      listLabel: string;
      /** 队列运行等待执行槽。 */
      waitingForSlot: string;
    };
    runTrigger: { scheduled: string; manual: string };
    runStatus: {
      queued: string;
      launching: string;
      running: string;
      success: string;
      unmet: string;
      failed: string;
      skipped: string;
      interrupted: string;
    };
    goal: {
      met: string;
      stopRequested: string;
      assumptionBadge: string;
      assumptionTooltip: string;
      unchecked: string;
      reasons: {
        missingEvidence: string;
        needsUserInput: string;
        externalWait: string;
        runFailed: string;
        goalNotMetYet: string;
        maxContinuations: string;
        noProgress: string;
        tokenCapped: string;
        loopCapped: string;
        recursionCapped: string;
        evaluatorFailed: string;
        noDurableEndOfTurn: string;
        threadChanged: string;
        noVerdict: string;
      };
    };
    runErrors: {
      restarted: string;
      leaseLost: string;
      queueTimeout: string;
      pausedWhileQueued: string;
      deletedWhileQueued: string;
      endReached: string;
      interrupted: string;
      launchFailed: string;
      failed: string;
    };
    apiErrors: {
      generic: string;
      invalidRequest: string;
      invalidSchedule: string;
      invalidScheduleType: string;
      invalidTimezone: string;
      intervalTooShort: string;
      intervalTooLong: string;
      onceInPast: string;
      onceTooSoon: string;
      onceTimePassed: string;
      invalidContextMode: string;
      reuseThreadRequiresThread: string;
      threadNotFound: string;
      invalidAssistant: string;
      unknownAssistant: string;
      invalidGoal: string;
      goalRequiresFreshThread: string;
      invalidStopCondition: string;
      invalidNotificationGroup: string;
      invalidMaxRuns: string;
      endAtInPast: string;
      endAtBeforeFirstRun: string;
      frequentRequiresLimit: string;
      maxRunsNotAboveUsed: string;
      limitsExhaustedRuns: string;
      limitsExhaustedEnd: string;
      taskNotFound: string;
      taskRunning: string;
      runQueued: string;
      taskChanged: string;
      taskFinished: string;
      taskQuotaExceeded: string;
      schedulerNotRunning: string;
      schedulerUnavailable: string;
      triggerFailed: string;
      permissionDenied: string;
    };
    /** 每个生命周期事件("{title}")的初始聊天中有一行被加粗。 */
    events: {
      stoppedWithCondition: string;
      stopped: string;
      autoPaused: string;
      finishedRuns: string;
      finishedOneRun: string;
      finishedEnd: string;
      /** 结束这个客户不知道的原因 */
      finished: string;
      onceDone: string;
      onceFailed: string;
      /** 线路编号 `aria-label`. */
      label: string;
      suffixLastFailed: string;
      suffixLastUnmet: string;
      suffixLastInterrupted: string;
      /** 显示为已忽略的任务标题。 */
      untitledTask: string;
    };
    card: {
      runs: string;
      stopsWhen: string;
      results: string;
      resultsFresh: string;
      resultsReuse: string;
      footer: string;
      deleted: string;
      trialStarted: string;
      schedulerOff: string;
      refreshFailed: string;
      label: string;
    };
    runThread: {
      scheduledRun: string;
      trialRun: string;
      runNumber: string;
      instructions: string;
      stopsWhen: string;
      notes: string;
      openTask: string;
    };
    header: {
      countLabel: string;
      countLabelOne: string;
      runTask: string;
    };
    recipes: {
      label: string;
      trending: { title: string; desc: string; prompt: string };
      news: { title: string; desc: string; prompt: string };
      issues: { title: string; desc: string; prompt: string };
      weekly: { title: string; desc: string; prompt: string };
    };
  };

  // Agents
  agents: {
    title: string;
    description: string;
    assignment: {
      action: string;
      assigned: string;
      description: string;
      search: string;
      empty: string;
      loadFailed: string;
      saveFailed: string;
      saved: string;
    };
    newAgent: string;
    importAgent: string;
    importTitle: string;
    importDescription: string;
    importName: string;
    importInvalidFile: string;
    importSuccess: string;
    exportAgent: string;
    exportSuccess: string;
    emptyTitle: string;
    emptyDescription: string;
    refreshList: string;
    listForbidden: string;
    listUnavailable: string;
    featureDisabledTitle: string;
    featureDisabledDescription: string;
    chat: string;
    delete: string;
    deleteConfirm: string;
    deleteSuccess: string;
    newChat: string;
    createPageTitle: string;
    createPageSubtitle: string;
    nameStepPlaceholder: string;
    draftOpening: string;
    draftReady: string;
    draftRevise: string;
    draftGenerate: string;
    draftGenerateMessage: string;
    draftPreview: string;
    draftPreviewHint: string;
    draftDescription: string;
    draftInstructions: string;
    draftKeepEditing: string;
    draftConfirm: string;
    draftIncomplete: string;
    draftReplyFailed: string;
    createDisabled: string;
    creating: string;
    agentSaveFailed: string;
    agentCreatedForName: string;
    startChatting: string;
    backToGallery: string;
    settings: string;
    settingsTitle: string;
    settingsDisplayName: string;
    settingsDisplayNameTooLong: string;
    settingsDisplayNameHint: string;
    settingsToolGroups: string;
    settingsToolGroupsHint: string;
    settingsToolGroupsAll: string;
    settingsToolGroupsLoadFailed: string;
    settingsToolGroupUnavailable: string;
    settingsDescription: string;
    databaseCapabilities: {
      title: string;
      auto_route: string;
      general_chat: string;
      data_query: string;
      skill_guidance: string;
      report_history: string;
      hint: string;
      manualHint: string;
      formats: string;
      pdf: string;
      docx: string;
      xlsx: string;
      historyHint: string;
      denied: string;
      unavailable: string;
      pending: string;
      stale: string;
      limit: string;
      alternative: (formats: string) => string;
      failed: string;
      preview: string;
      filename: string;
    };
    settingsDatabaseContext: string;
    settingsDatabaseFollowUpContext: string;
    settingsDatabaseContextHint: string;
    settingsKnowledge: string;
    settingsKnowledgeHint: string;
    settingsKnowledgeReset: string;
    settingsKnowledgeSaveToolAccess: string;
    settingsModel: string;
    settingsModelDefault: string;
    settingsModelSwitchNeedsCatalog: string;
    settingsReasoningUnsupported: string;
    settingsThinkingRequiredHint: string;
    settingsReasoningUnsupportedHint: string;
    settingsTemperature: string;
    settingsTemperatureHint: string;
    settingsMaxTokens: string;
    settingsMaxTokensPlaceholder: string;
    settingsThinking: string;
    settingsThinkingOn: string;
    settingsThinkingOff: string;
    settingsReasoningEffort: string;
    settingsInherit: string;
    settingsSaved: string;
    settingsInvalidTemperature: string;
    settingsInvalidMaxTokens: string;
  };

  // Breadcrumb
  breadcrumb: {
    workspace: string;
    chats: string;
  };

  // Workspace
  workspace: {
    githubTooltip: string;
    logout: string;
    gatewayUnavailable: string;
    gatewayUnavailableRetrying: string;
    modelLoadFailed: string;
    modelLoadRetry: string;
    modelLoadRetrying: string;
  };

  // Conversation
  conversation: {
    noMessages: string;
    startConversation: string;
    branchCreated: string;
    branchFailed: string;
    streamReplayGap: string;
    outlineLabel: string;
    outlineAttachmentFallback: string;
  };

  // Chats
  chats: {
    deleteChat: string;
    deleteConfirm: (title: string) => string;
    deleteFailed: string;
    noActiveChats: string;
    activeChats: string;
    archivedChats: string;
    archiveChat: string;
    restoreChat: string;
    archiveSuccess: string;
    restoreSuccess: string;
    archiveFailed: string;
    archiveDescription: string;
    undoArchive: string;
    noArchivedChats: string;
    noMatchingChats: string;
    loadChatsFailed: string;
    retryLoadChats: string;
    searchChats: string;
    branchLabel: (title: string, parentTitle: string) => string;
    loadMoreToSearch: string;
    loadingMore: string;
    loadOlderChats: string;
    pinChat: string;
    unpinChat: string;
    pinChatFailed: string;
  };

  // 会话来源和未读标记(侧栏和聊天列表)
  threads: {
    /** 仅使用未读点的文本和工具提示。 */
    unread: string;
    /** 未读行 `aria-label` 会话:"{title},未读". */
    unreadLabel: string;
    /**
     * 与原出地标记的标签相同，所以行名保
     * 留了:"{发地},{标题},未读".
     */
    unreadLabelWithOrigin: string;
    origin: {
      schedule: string;
      /** "从{提供方}}",为一 IM 通道会话。 `provider` 已经本地化了。 */
      fromProvider: (provider: string) => string;
      github: string;
      extension: string;
      /** 本地化 IM 提供方名，由提供方id键入。 */
      providers: {
        buzz: string;
        dingtalk: string;
        discord: string;
        feishu: string;
        github: string;
        qq: string;
        slack: string;
        telegram: string;
        wechat: string;
        wecom: string;
      };
    };
  };

  // Sidecar
  sidecar: {
    title: string;
    open: string;
    close: string;
    delete: string;
    deleteConfirm: string;
    deleteSuccess: string;
    deleteFailed: string;
    addToConversation: string;
    askInSideChat: string;
    reference: string;
    selectedTextFragment: string;
    selectedTextFragments: string;
    clearReferences: string;
    emptyTitle: string;
    emptyDescription: string;
    placeholder: string;
    send: string;
    sendFailed: string;
    noContext: string;
    continuing: string;
    selectionCrossesMessages: string;
  };

  // Channels
  channels: {
    title: string;
    connect: string;
    modify: string;
    reconnect: string;
    disconnect: string;
    connected: string;
    notConnected: string;
    pending: string;
    revoked: string;
    disabled: string;
    unconfigured: string;
    unavailable: string;
    unavailableShort: string;
    setupTitle: (name: string) => string;
    setupEditTitle: (name: string) => string;
    setupDescription: string;
    wechatQr: {
      restart: string;
      restartHint: string;
      restartKeepCommand: string;
      autoSave: string;
      verifyTitle: string;
      verifyDescription: string;
      verifyLabel: string;
      verifySubmit: string;
      verifying: string;
      network: string;
      invalid_response: string;
      verification_rejected: string;
      verification_blocked: string;
      already_bound: string;
      saved: string;
      savedDescription: string;
      bindTitle: string;
      bindDescription: string;
      bindWaiting: string;
      bindLoading: string;
      bindFailed: string;
      bindExpired: string;
      bindRetry: string;
      copyCommand: string;
      copied: string;
      copyFailed: string;
      connectedTitle: string;
      connectedDescription: string;
      done: string;

      methodLabel: string;
      tokenTitle: string;
      tokenDescription: string;
      tokenPlaceholder: string;
      tokenHint: string;
      privacy: string;
      waiting: string;
      scannedTitle: string;
      expiredTitle: string;
      failedTitle: string;
      login: string;
      manual: string;
      description: string;
      loading: string;
      imageTitle: string;
      scan: string;
      scanned: string;
      expired: string;
      failed: string;
      confirmed: string;
      retry: string;
    };
    /** 应用软件的 `/connect <code>` 对话框，通过给机器人发信息来链接。 */
    bindingCode: {
      description: (provider: string) => string;
      loading: string;
      copy: string;
      copied: string;
      copyFailed: string;
      expiresAt: (time: string) => string;
      waiting: (provider: string) => string;
      connected: (provider: string) => string;
      done: string;
      expired: string;
      newCode: string;
      failed: string;
      tooManyCodes: string;
      retry: string;
    };
    saveAndConnect: string;
    saveChanges: string;
    descriptions: Record<string, string>;
    connectedAs: (name: string) => string;
    /** 计划任务更新是否到达了这个app提供方卡上一条被变音的行). */
    scheduledUpdates: {
      supported: string;
      supportedAfterConnect: string;
      unsupported: string;
    };
  };

  // 页面标题(文件标题)
  pages: {
    appName: string;
    chats: string;
    newChat: string;
    untitled: string;
  };

  // 工具调用
  toolCalls: {
    details: string;
    failed: string;
    scheduleTaskPending: string;
    stopScheduledTaskPending: string;
    toolName: string;
    callId: string;
    input: string;
    result: string;
    error: string;
    noResult: string;
    emptyResult: string;
    truncated: string;
    moreSteps: (count: number) => string;
    lessSteps: string;
    executeCommand: string;
    presentFiles: string;
    needYourHelp: string;
    useTool: (toolName: string) => string;
    searchForRelatedInfo: string;
    searchForRelatedImages: string;
    searchFor: (query: string) => string;
    searchForRelatedImagesFor: (query: string) => string;
    searchOnWebFor: (query: string) => string;
    viewWebPage: string;
    listFolder: string;
    readFile: string;
    writeFile: string;
    clickToViewContent: string;
    writeTodos: string;
    skillInstallTooltip: string;
    browserNavigate: (url: string) => string;
    browserNavigateGeneric: string;
    browserClick: string;
    browserType: string;
    browserSnapshot: string;
    browserGetText: string;
    browserBack: string;
    browserScreenshot: string;
    browserClose: string;
    scheduleTaskCreate: string;
    scheduleTaskUpdate: string;
    scheduleTaskList: string;
    scheduleTaskPause: string;
    scheduleTaskResume: string;
    scheduleTaskDelete: string;
    scheduleTaskNote: string;
    scheduleTaskTrial: string;
    scheduleTaskGeneric: string;
    scheduleTaskFailed: string;
    stopScheduledTask: string;
  };

  humanInput: {
    answered: string;
    pending: string;
    readOnly: string;
    otherLabel: string;
    otherPlaceholder: string;
    submit: string;
    emptyError: string;
    requiredError: string;
    requiredA11yLabel: string;
    selectPlaceholder: string;
    answeredValue: (value: string) => string;
  };

  // Uploads
  uploads: {
    uploading: string;
    uploadingFiles: string;
    limitsHint: (
      maxFiles: number,
      maxFileSize: string,
      maxTotalSize: string,
    ) => string;
    filesTooLarge: (files: string, maxFileSize: string) => string;
    tooManyFiles: (count: number, maxFiles: number) => string;
    totalSizeTooLarge: (count: number, maxTotalSize: string) => string;
  };

  // Subtasks
  subtasks: {
    subtask: string;
    executing: (count: number) => string;
    in_progress: string;
    completed: string;
    failed: string;
  };

  // 调用
  tokenUsage: {
    title: string;
    label: string;
    input: string;
    output: string;
    total: string;
    view: string;
    unavailable: string;
    unavailableShort: string;
    collecting: string;
    note: string;
    presets: {
      off: string;
      summary: string;
      perTurn: string;
      debug: string;
    };
    presetDescriptions: {
      off: string;
      summary: string;
      perTurn: string;
      debug: string;
    };
    finalAnswer: string;
    stepTotal: string;
    sharedAttribution: string;
    subagent: (description: string) => string;
    startTodo: (content: string) => string;
    completeTodo: (content: string) => string;
    updateTodo: (content: string) => string;
    removeTodo: (content: string) => string;
  };

  contextUsage: {
    label: string;
    title: string;
    badgeAriaLabel: (percentage: string) => string;
  };

  // Shortcuts
  shortcuts: {
    searchActions: string;
    noResults: string;
    actions: string;
    keyboardShortcuts: string;
    keyboardShortcutsDescription: string;
    openCommandPalette: string;
    toggleSidebar: string;
  };

  // Settings
  administration: {
    navigation: {
      basic: string;
      members: string;
      assignedAgents: string;
      joint: string;
      quality: string;
      backToList: string;
      applicationOverview: string;
      organizationViews: string;
      organizationTree: string;
      sourcesAndDictionary: string;
      metricsAndJoint: string;
      qualityCases: string;
      systemConnections: string;
      glossary: string;
      studio: string;
      studioDesk: string;
      operations: string;
      runtime: string;
      brand: string;
      back: string;
      sections: string;
      pages: string;
      organization: string;
      applications: string;
      agents: string;
      permissions: string;
      usage: string;
      agentList: string;
      routing: string;
      context: string;
      roles: string;
      audit: string;
      auditDescription: string;
      companyUsage: string;
      userUsage: string;
      detailUsage: string;
      billing: string;
      monitor: string;
      tree: string;
      agentTree: string;
      collapse: string;
      expand: string;
      openUsers: string;
      sources: string;
      knowledge: string;
      metrics: string;
      noSource: string;
      openSource: string;
    };
    title: string;
    denied: string;
    reload: string;
    records: {
      add: string;
      view: string;
      edit: string;
      delete: string;
      search: string;
      actions: string;
      company: string;
      department: string;
      title: string;
      sourceFields: string;
      basic: string;
      detail: string;
      source: string;
      extension: string;
      identity: string;
      timestamp: string;
      deleteDescription: string;
      saved: string;
      deleted: string;
      failed: string;
    };
    employees: {
      title: string;
      description: string;
      add: string;
      view: string;
      edit: string;
      delete: string;
      confirmDelete: string;
      deleteHint: string;
      formHint: string;
      empty: string;
      noMatches: string;
      noDepartments: string;
      search: string;
      departmentSearch: string;
      choose: string;
      direct: string;
      employee_no: string;
      name: string;
      company: string;
      department: string;
      companyId: string;
      departmentId: string;
      position: string;
      mobile: string;
      email: string;
      contacts: string;
      invalid: string;
      invalidMobile: string;
      invalidEmail: string;
      saved: string;
      deleted: string;
      failed: string;
      loadFailed: string;
    };
    directory: {
      companies: string;
      departments: string;
      search: string;
      name: string;
      code: string;
      parentCompany: string;
      parentDepartment: string;
      company: string;
      status: string;
      active: string;
      empty: string;
      previous: string;
      next: string;
      page: string;
    };
    importOrganization: {
      title: string;
      description: string;
      file: string;
      submit: string;
      submitting: string;
      invalidFile: string;
      failed: string;
      completed: string;
    };
    users: {
      member: string;
      unit: string;
      authority: string;
      applications: string;
      system: string;
      regional: string;
      employee: string;
      pending: string;
      checkSSO: string;
      unbound: string;
      unknown: string;
      noScope: string;
      branch: string;
      own: string;
      until: string;
      missingRole: string;
      missingApp: string;
      unavailable: string;
      title: string;
      description: string;
      add: string;
      createDescription: string;
      initialPassword: string;
      passwordHint: string;
      created: string;
      createFailed: string;
      invalidAccount: string;
      emailExists: string;
      loading: string;
      failed: string;
      empty: string;
      role: string;
      active: string;
      disabled: string;
      disable: string;
      enable: string;
      updateFailed: string;
    };
    organization: {
      title: string;
      loading: string;
      failed: string;
      empty: string;
      emptyBranch: string;
      loadMore: string;
      company: string;
      department: string;
      inactive: string;
    };
  };

  account: {
    title: string;
    profileTitle: string;
    email: string;
    role: string;
    changePasswordTitle: string;
    changePasswordDescription: string;
    ssoProvider: string;
    ssoPasswordDescription: string;
    ssoPasswordMessage: string;
    currentPassword: string;
    newPassword: string;
    confirmNewPassword: string;
    passwordMismatch: string;
    passwordTooShort: string;
    passwordChangedSuccess: string;
    networkError: string;
    updating: string;
    updatePassword: string;
    signOut: string;
  };

  runtimePreferences: {
    run: { title: string; description: string };
    skills: { title: string; description: string };
    chat: { title: string; description: string };
    defaultValue: string;
    resetHint: string;
    signIn: string;
    loading: string;
    loadFailed: string;
    retry: string;
    save: string;
    saving: string;
    saved: string;
    saveFailed: string;
    range: (min: number, max: number) => string;
    fields: Record<
      | "run_max_steps"
      | "run_timeout_seconds"
      | "skill_context_kib"
      | "chat_history_turns",
      { label: string; hint: string }
    >;
  };
  settings: {
    title: string;
    description: string;
    models: {
      title: string;
      description: string;
      adminOnly: string;
      add: string;
      loading: string;
      failed: string;
      reload: string;
      empty: string;
      yaml: string;
      enabled: string;
      disabled: string;
      conflict: string;
      edit: string;
      enable: string;
      disable: string;
      formDescription: string;
      provider: string;
      name: string;
      displayName: string;
      endpoint: string;
      modelId: string;
      keepKey: string;
      optionalKey: string;
      clearKey: string;
      contextWindow: string;
      maxTokens: string;
      vision: string;
      cancel: string;
      test: string;
      working: string;
      save: string;
      saved: string;
      success: string;
      tool_call_missing: string;
      connection_failed: string;
      customProvider: string;
      apiKey: string;
      advanced: string;
      providerDefault: string;
      requiredKey: string;
      providerChanged: string;
      missing_api_key: string;
      authentication_failed: string;
      response_limit: string;
      revisionConflict: string;
      keyOrCapabilities: string;
      invalidModel: string;
    };
    sections: {
      models: string;
      appearance: string;
      channels: string;
      memory: string;
      subagents: string;
      notification: string;
      about: string;
    };
    memory: {
      title: string;
      description: string;
      empty: string;
      rawJson: string;
      exportButton: string;
      exportSuccess: string;
      importButton: string;
      importConfirmTitle: string;
      importConfirmDescription: string;
      importFileLabel: string;
      importInvalidFile: string;
      importSuccess: string;
      manualFactSource: string;
      addFact: string;
      addFactTitle: string;
      editFactTitle: string;
      addFactSuccess: string;
      editFactSuccess: string;
      clearAll: string;
      clearAllConfirmTitle: string;
      clearAllConfirmDescription: string;
      clearAllSuccess: string;
      factDeleteConfirmTitle: string;
      factDeleteConfirmDescription: string;
      factDeleteSuccess: string;
      factContentLabel: string;
      factCategoryLabel: string;
      factConfidenceLabel: string;
      factContentPlaceholder: string;
      factCategoryPlaceholder: string;
      factConfidenceHint: string;
      factSave: string;
      factValidationContent: string;
      factValidationConfidence: string;
      noFacts: string;
      summaryReadOnly: string;
      memoryFullyEmpty: string;
      factPreviewLabel: string;
      searchPlaceholder: string;
      filterAll: string;
      filterFacts: string;
      filterSummaries: string;
      noMatches: string;
      markdown: {
        overview: string;
        userContext: string;
        work: string;
        personal: string;
        topOfMind: string;
        cognitiveStyle: string;
        historyBackground: string;
        recentMonths: string;
        earlierContext: string;
        longTermBackground: string;
        updatedAt: string;
        facts: string;
        empty: string;
        table: {
          category: string;
          confidence: string;
          confidenceLevel: {
            veryHigh: string;
            high: string;
            normal: string;
            unknown: string;
          };
          content: string;
          source: string;
          unknown: string;
          createdAt: string;
          view: string;
        };
      };
    };
    appearance: {
      themeTitle: string;
      themeDescription: string;
      system: string;
      light: string;
      dark: string;
      systemDescription: string;
      lightDescription: string;
      darkDescription: string;
      languageTitle: string;
      languageDescription: string;
    };
    tools: {
      adminRequired: string;
      empty: string;
      addServer: string;
      addServerDescription: string;
      addServerPlaceholder: string;
      serverDefinitionLabel: string;
      definitionEmpty: string;
      definitionInvalidJson: string;
      definitionRootNotObject: string;
      definitionNoServers: string;
      definitionServerNotObject: string;
      editServer: string;
      editServerDescription: string;
      editSingleServer: string;
      editServerNameMismatch: string;
      serverAlreadyExists: string;
      removeServer: string;
      removeServerDescription: string;
      unnamedServer: string;
    };
    subagents: {
      title: string;
      description: string;
      executionNote: string;
      adminNote: string;
      create: string;
      empty: string;
      sourceBuiltin: string;
      sourceConfig: string;
      sourceManaged: string;
      conflict: string;
      overridden: string;
      createTitle: string;
      editTitle: string;
      name: string;
      nameHint: string;
      displayName: string;
      descriptionLabel: string;
      systemPrompt: string;
      model: string;
      inheritModel: string;
      tools: string;
      skills: string;
      listModeAll: string;
      listModeNone: string;
      listModeSelected: string;
      listNamesPlaceholder: string;
      maxTurns: string;
      timeout: string;
      created: string;
      saved: string;
      deleted: string;
      deleteConfirm: string;
      bindingTitle: string;
      bindingDescription: string;
      allAllowed: string;
      noneAllowed: string;
      selectedAllowed: string;
      missing: string;
    };
    channels: {
      title: string;
      description: string;
      disabled: string;
    };
    integrations: {
      title: string;
      description: string;
      refresh: string;
      install: string;
      reinstall: string;
      installing: string;
      ready: string;
      pending: string;
      available: string;
      unavailable: string;
      connected: string;
      loadFailed: string;
      adminRequired: string;
      lark: {
        title: string;
        description: string;
        skillPack: string;
        gatewayCli: string;
        auth: string;
        sandboxRuntime: string;
        sandboxRuntimeInitContainer: string;
        sandboxRuntimeBroker: string;
        sandboxRuntimeGatewayDownload: string;
        sandboxRuntimeNotReady: string;
        notInstalled: string;
        skillsInstalled: (installed: number, expected: number) => string;
        installedVersion: (version: string) => string;
        updateAvailable: (version: string) => string;
        runtimeVersionMismatch: string;
        authNotConfigured: string;
        authConfigured: string;
        authConfiguredFor: (user: string) => string;
        connect: string;
        authStarting: string;
        checkingConnection: string;
        connectedAction: string;
        requestPermissions: string;
        alreadyConnected: string;
        changeAppButton: string;
        changeAppTitle: string;
        changeAppDescription: string;
        changeAppIdLabel: string;
        changeAppSecretLabel: string;
        changeAppAuthResetNote: string;
        changeAppSubmit: string;
        changeAppReRegister: string;
        changeAppSwitched: string;
        brandFeishu: string;
        brandLark: string;
        connectionStarted: string;
        connectionReady: string;
        authStarted: string;
        authorizationStillPending: string;
        permissionTitle: string;
        permissionDescription: string;
        authDomains: Record<
          | "approval"
          | "apps"
          | "attendance"
          | "base"
          | "calendar"
          | "contact"
          | "docs"
          | "drive"
          | "event"
          | "im"
          | "mail"
          | "markdown"
          | "mindnotes"
          | "minutes"
          | "note"
          | "okr"
          | "sheets"
          | "slides"
          | "task"
          | "vc"
          | "wiki"
          | "all",
          { label: string; description: string }
        >;
        customScopeLabel: string;
        customScopePlaceholder: string;
        customScopeDescription: string;
        openConnectionLinkTitle: string;
        openConnectionLinkDescription: string;
        openAuthLinkTitle: string;
        openAuthLinkDescription: string;
        waitingAuthTitle: string;
        waitingAuthDescription: string;
        openAuthLink: string;
        copyAuthLink: string;
        completeAuth: string;
        continueAuth: string;
        preparingAuthorization: string;
        completingAuth: string;
        authExpiresIn: (seconds: number) => string;
        installingTitle: string;
        installingDescription: string;
        installNextTitle: string;
        installNextDescription: string;
        cliNextTitle: string;
        cliNextDescription: string;
        configuredTitle: string;
        configuredDescription: string;
        connectedTitle: string;
        connectedDescription: string;
        authNextTitle: string;
        authNextDescription: string;
      };
    };
    skills: {
      diagnosticsTitle: string;
      diagnosticsScope: string;
      diagnosticsInvalid: string;
      diagnosticsQuote: string;
      diagnosticsRefresh: string;
      diagnosticsRefreshing: string;
      diagnosticsFailed: string;
      diagnosticsReloadFailed: string;
      exportPrevious: string;
      exportNotices: Record<string, string>;
      deleteSkill: string;
      deleteTitle: string;
      deleteHint: string;
      deleteConfirm: string;
      deleteSuccess: string;
      deleteFailed: string;
      deleteMissing: string;
      historyTitle: string;
      historyHint: string;
      historyEmpty: string;
      historyBefore: string;
      historyRollback: string;
      historySame: string;
      historyDiff: string;
      historyRestore: string;
      historyConfirm: string;
      historyWarning: string;
      historySuccess: string;
      historyDenied: string;
      historyFailed: string;
      historyBlocked: string;
      historyConflict: string;
      exportSkill: string;
      exportTitle: string;
      exportDescription: string;
      exportLoading: string;
      exportFiles: string;
      exportDirectories: string;
      exportSize: string;
      exportContents: string;
      exportMore: string;
      exportRequirements: string;
      exportCompatibility: string;
      exportTools: string;
      exportSecrets: string;
      exportOptional: string;
      exportRequired: string;
      exportUndeclared: string;
      exportNone: string;
      exportScope: string;
      exportWarnings: string;
      exportWarningDescription: string;
      exportBlocked: string;
      exportDownload: string;
      exportDownloading: string;
      exportHandedOff: string;
      exportChanged: string;
      exportRefresh: string;
      exportFailed: string;
      exportBusy: string;
      exportTimeout: string;
      exportLimit: string;
      exportNotFound: string;
      createSkill: string;
      emptyTitle: string;
      emptyDescription: string;
      emptyButton: string;
      adminRequired: string;
      installAdminRequired: string;
      installFromFile: string;
      installingArchive: string;
      invalidArchive: string;
      archiveTooLarge: string;
      installFailed: string;
    };
    notification: {
      title: string;
      description: string;
      requestPermission: string;
      deniedHint: string;
      testButton: string;
      testTitle: string;
      testBody: string;
      notSupported: string;
      disableNotification: string;
      channels: {
        title: string;
        description: string;
        providers: {
          feishu: string;
          wecom: string;
          wechat: string;
          qq: string;
        };
        toggleLabel: (provider: string) => string;
        eventsTitle: string;
        eventsDescription: string;
        events: {
          run_completed: string;
          run_failed: string;
          human_input_requested: string;
        };
        eventToggleLabel: (event: string) => string;
        loading: string;
        saving: string;
        loadFailed: string;
        saveFailed: string;
        unavailable: string;
        empty: string;
        retry: string;
      };
    };
    acknowledge: {
      emptyTitle: string;
      emptyDescription: string;
    };
  };

  // 登录/ Auth
  login: {
    signInTitle: string;
    createAccountTitle: string;
    email: string;
    emailPlaceholder: string;
    password: string;
    passwordPlaceholder: string;
    rememberMe: string;
    rememberMeDescription: string;
    pleaseWait: string;
    signIn: string;
    createAccount: string;
    createAdminAccount: string;
    adminSetupRequiredTitle: string;
    adminSetupRequiredDescription: string;
    orContinueWith: string;
    ssoHint: string;
    continueWith: (provider: string) => string;
    noAccountSignUp: string;
    haveAccountSignIn: string;
    backToHome: string;
    networkError: string;
    serviceUnavailableTitle: string;
    serviceUnavailableDescription: string;
    retry: string;
    authFailed: string;
    errors: {
      sso_failed: string;
      sso_cancelled: string;
      sso_account_exists: string;
      sso_not_allowed: string;
      account_disabled: string;
      invalid_email: string;
      password_too_short: string;
      registration_password_too_short: string;
    };
  };
}
