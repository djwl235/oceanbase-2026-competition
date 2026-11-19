/**
 * Study Workbench - 拾证 Frontend Application
 */

(function() {
    'use strict';

    // API base URL (same origin)
    const API_BASE = '';

    // Current evidence for card creation
    let currentEvidence = null;
    let currentCardId = null;

    // Utility functions
    function showToast(message, type = 'info') {
        const toast = document.getElementById('toast');
        const toastMessage = document.getElementById('toast-message');
        toastMessage.textContent = message;
        toast.className = 'toast ' + type;
        toast.style.display = 'block';

        setTimeout(() => {
            toast.style.display = 'none';
        }, 3000);
    }

    function createElement(tag, className, textContent) {
        const el = document.createElement(tag);
        if (className) el.className = className;
        if (textContent !== undefined) el.textContent = textContent;
        return el;
    }

    async function apiRequest(url, options = {}) {
        try {
            const response = await fetch(API_BASE + url, {
                headers: {
                    'Content-Type': 'application/json',
                },
                ...options,
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || `HTTP ${response.status}`);
            }

            return data;
        } catch (error) {
            console.error('API Error:', error);
            throw error;
        }
    }

    // Load health stats
    async function loadStats() {
        try {
            const stats = await apiRequest('/api/health');
            document.getElementById('stat-docs').textContent = stats.documents;
            document.getElementById('stat-chunks').textContent = stats.chunks;
            document.getElementById('stat-cards').textContent = stats.cards;
        } catch (error) {
            console.error('Failed to load stats:', error);
        }
    }

    // Load courses for dropdowns
    async function loadCourses() {
        try {
            const docs = await apiRequest('/api/documents');
            const courses = [...new Set(docs.map(d => d.course))].sort();

            const searchCourse = document.getElementById('search-course');
            const cardCourse = document.getElementById('card-course');

            // Keep first option (All courses)
            searchCourse.innerHTML = '<option value="">全部课程</option>';
            cardCourse.innerHTML = '<option value="">全部课程</option>';

            courses.forEach(course => {
                const option1 = document.createElement('option');
                option1.value = course;
                option1.textContent = course;
                searchCourse.appendChild(option1);

                const option2 = document.createElement('option');
                option2.value = course;
                option2.textContent = course;
                cardCourse.appendChild(option2);
            });
        } catch (error) {
            console.error('Failed to load courses:', error);
        }
    }

    // Load documents list
    async function loadDocuments() {
        try {
            const docs = await apiRequest('/api/documents');
            const container = document.getElementById('documents-container');

            if (docs.length === 0) {
                container.innerHTML = '<div class="empty-state">暂无资料，请导入或加载示例</div>';
                return;
            }

            container.innerHTML = '';
            docs.forEach(doc => {
                const item = createElement('div', 'document-item');

                const header = createElement('div', 'document-item-header');
                const title = createElement('span', 'document-item-title', doc.title);
                const course = createElement('span', 'document-item-course', doc.course);
                header.appendChild(title);
                header.appendChild(course);

                const idDiv = createElement('div', 'document-item-id', 'ID: ' + doc.doc_id);

                const actions = createElement('div', 'document-item-actions');
                const viewBtn = createElement('button', 'btn btn-small btn-secondary', '查看原文');
                viewBtn.addEventListener('click', () => viewDocument(doc.doc_id));

                const deleteBtn = createElement('button', 'btn btn-small btn-danger', '删除');
                deleteBtn.addEventListener('click', () => deleteDocument(doc.doc_id));

                actions.appendChild(viewBtn);
                actions.appendChild(deleteBtn);

                item.appendChild(header);
                item.appendChild(idDiv);
                item.appendChild(actions);
                container.appendChild(item);
            });
        } catch (error) {
            showToast('加载资料失败: ' + error.message, 'error');
        }
    }

    // Import document
    document.getElementById('import-form').addEventListener('submit', async (e) => {
        e.preventDefault();

        const data = {
            doc_id: document.getElementById('doc-id').value.trim(),
            title: document.getElementById('doc-title').value.trim(),
            course: document.getElementById('doc-course').value.trim(),
            text: document.getElementById('doc-text').value,
        };

        try {
            await apiRequest('/api/documents', {
                method: 'POST',
                body: JSON.stringify(data),
            });

            showToast('资料导入成功', 'success');
            document.getElementById('import-form').reset();
            await Promise.all([loadStats(), loadDocuments(), loadCourses()]);
        } catch (error) {
            showToast('导入失败: ' + error.message, 'error');
        }
    });

    // Load example document
    document.getElementById('load-example').addEventListener('click', async () => {
        const example = {
            doc_id: 'example-ds-001',
            title: '数据结构基础概念',
            course: '数据结构',
            text: `数据结构是计算机存储、组织数据的方式。常见的数据结构包括数组、链表、栈、队列、树和图等。

数组是一种线性数据结构，元素在内存中连续存储，支持随机访问，时间复杂度为O(1)。但插入和删除操作可能需要移动大量元素，时间复杂度为O(n)。

链表由节点组成，每个节点包含数据和指向下一个节点的指针。链表的插入和删除操作效率高，时间复杂度为O(1)，但不支持随机访问，查找需要遍历，时间复杂度为O(n)。

栈是一种后进先出（LIFO）的数据结构，主要操作包括压栈（push）和弹栈（pop），时间复杂度均为O(1)。栈常用于函数调用、表达式求值等场景。

队列是一种先进先出（FIFO）的数据结构，主要操作包括入队（enqueue）和出队（dequeue），时间复杂度均为O(1)。队列常用于任务调度、缓冲等场景。

树是一种非线性数据结构，由节点和边组成。二叉树是每个节点最多有两个子节点的树。二叉搜索树（BST）满足左子节点小于父节点，右子节点大于父节点的性质，查找、插入、删除的平均时间复杂度为O(log n)。

图由顶点（vertex）和边（edge）组成，可以表示复杂的关系网络。图的遍历算法包括深度优先搜索（DFS）和广度优先搜索（BFS）。`,
        };

        document.getElementById('doc-id').value = example.doc_id;
        document.getElementById('doc-title').value = example.title;
        document.getElementById('doc-course').value = example.course;
        document.getElementById('doc-text').value = example.text;

        showToast('已加载示例数据，请点击"导入资料"按钮', 'info');
    });

    // View document detail
    async function viewDocument(docId) {
        try {
            const doc = await apiRequest(`/api/documents/${encodeURIComponent(docId)}`);

            document.getElementById('detail-doc-id').textContent = doc.doc_id;
            document.getElementById('detail-title').textContent = doc.title;
            document.getElementById('detail-course').textContent = doc.course;
            document.getElementById('detail-revision').textContent = doc.revision;
            document.getElementById('detail-text').textContent = doc.original_text;

            document.getElementById('document-modal').style.display = 'flex';
        } catch (error) {
            showToast('加载文档失败: ' + error.message, 'error');
        }
    }

    // Delete document
    async function deleteDocument(docId) {
        if (!confirm('确定要删除文档 "' + docId + '" 吗？相关的复习卡将标记为过期。')) {
            return;
        }

        try {
            await apiRequest(`/api/documents/${encodeURIComponent(docId)}`, {
                method: 'DELETE',
            });

            showToast('文档已删除', 'success');
            await Promise.all([loadStats(), loadDocuments(), loadCourses()]);
        } catch (error) {
            showToast('删除失败: ' + error.message, 'error');
        }
    }

    // Close document modal
    document.getElementById('close-document').addEventListener('click', () => {
        document.getElementById('document-modal').style.display = 'none';
    });

    // Search
    document.getElementById('search-btn').addEventListener('click', performSearch);
    document.getElementById('search-q').addEventListener('keypress', (e) => {
        if (e.key === 'Enter') {
            performSearch();
        }
    });

    async function performSearch() {
        const q = document.getElementById('search-q').value.trim();
        const course = document.getElementById('search-course').value;
        const topk = document.getElementById('search-topk').value;

        if (!q) {
            showToast('请输入搜索关键词', 'error');
            return;
        }

        const params = new URLSearchParams({ q, topk });
        if (course) {
            params.append('course', course);
        }

        try {
            const results = await apiRequest(`/api/search?${params}`);
            displaySearchResults(results);
        } catch (error) {
            showToast('搜索失败: ' + error.message, 'error');
        }
    }

    function displaySearchResults(results) {
        const container = document.getElementById('results-container');

        if (results.length === 0) {
            container.innerHTML = '<div class="empty-state">未找到匹配结果</div>';
            return;
        }

        container.innerHTML = '';
        results.forEach(result => {
            const item = createElement('div', 'result-item');

            const header = createElement('div', 'result-header');
            const title = createElement('span', 'result-title', result.title);
            const score = createElement('span', 'result-score', '相关度: ' + result.score.toFixed(2));
            header.appendChild(title);
            header.appendChild(score);

            const excerpt = createElement('div', 'result-excerpt', result.excerpt);

            const meta = createElement('div', 'result-meta');
            const courseSpan = createElement('span', '', '课程: ' + result.course);
            const chunkSpan = createElement('span', '', '片段: #' + result.chunk_no);
            const citation = createElement('span', 'result-citation', result.citation);
            meta.appendChild(courseSpan);
            meta.appendChild(chunkSpan);
            meta.appendChild(citation);

            item.appendChild(header);
            item.appendChild(excerpt);
            item.appendChild(meta);

            item.addEventListener('click', () => viewEvidence(result.evidence_id));
            container.appendChild(item);
        });
    }

    // View evidence
    async function viewEvidence(evidenceId) {
        try {
            const evidence = await apiRequest(`/api/evidence/${evidenceId}`);
            currentEvidence = evidence;

            document.getElementById('evidence-doc').textContent = evidence.doc_id;
            document.getElementById('evidence-course').textContent = evidence.course;
            document.getElementById('evidence-revision').textContent = evidence.revision;
            document.getElementById('evidence-citation').textContent = evidence.citation;
            document.getElementById('evidence-text').textContent = evidence.content;

            document.getElementById('evidence-modal').style.display = 'flex';
        } catch (error) {
            showToast('加载证据失败: ' + error.message, 'error');
        }
    }

    // Close evidence modal
    document.getElementById('close-evidence').addEventListener('click', () => {
        document.getElementById('evidence-modal').style.display = 'none';
    });

    // Create card from evidence
    document.getElementById('create-card-btn').addEventListener('click', () => {
        if (!currentEvidence) {
            showToast('请先选择证据', 'error');
            return;
        }

        // Generate a UUID-like ID
        const uuid = 'card-' + Date.now() + '-' + Math.random().toString(36).substr(2, 9);
        document.getElementById('card-id-input').value = uuid;
        document.getElementById('card-prompt').value = '';
        document.getElementById('card-answer').value = '';

        document.getElementById('evidence-modal').style.display = 'none';
        document.getElementById('card-modal').style.display = 'flex';
    });

    // Close card modal
    document.getElementById('close-card').addEventListener('click', () => {
        document.getElementById('card-modal').style.display = 'none';
    });

    // Submit card form
    document.getElementById('card-form').addEventListener('submit', async (e) => {
        e.preventDefault();

        if (!currentEvidence) {
            showToast('缺少证据信息', 'error');
            return;
        }

        const data = {
            card_id: document.getElementById('card-id-input').value.trim(),
            evidence_id: currentEvidence.evidence_id,
            prompt: document.getElementById('card-prompt').value.trim(),
            answer: document.getElementById('card-answer').value.trim(),
        };

        try {
            await apiRequest('/api/cards', {
                method: 'POST',
                body: JSON.stringify(data),
            });

            showToast('复习卡创建成功', 'success');
            document.getElementById('card-modal').style.display = 'none';
            await Promise.all([loadStats(), loadCards()]);
        } catch (error) {
            if (error.message.includes('conflict')) {
                showToast('卡片ID已存在且内容不同', 'error');
            } else {
                showToast('创建失败: ' + error.message, 'error');
            }
        }
    });

    // Load cards
    async function loadCards() {
        const course = document.getElementById('card-course').value;
        const status = document.getElementById('card-status').value;

        const params = new URLSearchParams();
        if (course) params.append('course', course);
        if (status) params.append('status', status);

        try {
            const cards = await apiRequest(`/api/cards?${params}`);
            displayCards(cards);
        } catch (error) {
            showToast('加载复习卡失败: ' + error.message, 'error');
        }
    }

    function displayCards(cards) {
        const container = document.getElementById('cards-container');

        if (cards.length === 0) {
            container.innerHTML = '<div class="empty-state">暂无复习卡，从检索结果创建</div>';
            return;
        }

        container.innerHTML = '';
        cards.forEach(card => {
            const item = createElement('div', 'card-item');

            let statusClass = 'status-new';
            let statusText = '新建';
            if (card.status === 'learning') {
                statusClass = 'status-learning';
                statusText = '学习中';
            } else if (card.status === 'mastered') {
                statusClass = 'status-mastered';
                statusText = '已掌握';
            }

            if (card.expired_reason) {
                statusClass = 'status-expired';
                statusText = card.expired_reason === 'source_updated' ? '源已更新' : '源已删除';
            }

            const header = createElement('div', 'card-header');
            const prompt = createElement('span', 'card-prompt', card.prompt);
            const status = createElement('span', 'status-pill ' + statusClass, statusText);
            header.appendChild(prompt);
            header.appendChild(status);

            const meta = createElement('div', 'card-meta',
                '课程: ' + card.course + ' | 复习次数: ' + card.review_count);

            const preview = createElement('div', 'card-preview', card.answer);

            item.appendChild(header);
            item.appendChild(meta);
            item.appendChild(preview);

            if (card.expired_reason) {
                const warningText = card.expired_reason === 'source_updated' ? '源文档已更新' : '源文档已删除';
                const warning = createElement('div', 'expired-warning', '⚠️ ' + warningText);
                item.appendChild(warning);
            }

            item.addEventListener('click', () => reviewCard(card.card_id));
            container.appendChild(item);
        });
    }

    // Refresh cards button
    document.getElementById('refresh-cards').addEventListener('click', loadCards);

    // Card filter change
    document.getElementById('card-course').addEventListener('change', loadCards);
    document.getElementById('card-status').addEventListener('change', loadCards);

    // Review card
    async function reviewCard(cardId) {
        try {
            const card = await apiRequest(`/api/cards/${encodeURIComponent(cardId)}`);
            currentCardId = cardId;

            document.getElementById('review-prompt').textContent = card.prompt;
            document.getElementById('review-answer-text').textContent = card.answer;
            document.getElementById('review-answer-text').style.display = 'none';

            const sourceInfo = '文档: ' + card.doc_id + ' | 课程: ' + card.course + ' | 版本: ' + card.revision;
            document.getElementById('review-source-info').textContent = sourceInfo;

            const snapshot = card.evidence_snapshot;
            document.getElementById('review-evidence-text').textContent = snapshot.content || JSON.stringify(snapshot);

            let statusText = '新建';
            if (card.status === 'learning') statusText = '学习中';
            if (card.status === 'mastered') statusText = '已掌握';
            document.getElementById('review-status').textContent = statusText;
            document.getElementById('review-count').textContent = card.review_count;

            const expiredWarning = document.getElementById('review-expired');
            const reviewActions = document.getElementById('review-actions');

            if (card.expired_reason) {
                expiredWarning.style.display = 'block';
                reviewActions.style.display = 'none';
            } else {
                expiredWarning.style.display = 'none';
                reviewActions.style.display = 'flex';
            }

            document.getElementById('review-modal').style.display = 'flex';
        } catch (error) {
            showToast('加载卡片失败: ' + error.message, 'error');
        }
    }

    // Toggle answer visibility
    document.getElementById('toggle-answer').addEventListener('click', () => {
        const answerDiv = document.getElementById('review-answer-text');
        answerDiv.style.display = answerDiv.style.display === 'none' ? 'block' : 'none';
    });

    // Close review modal
    document.getElementById('close-review').addEventListener('click', () => {
        document.getElementById('review-modal').style.display = 'none';
    });

    // Review actions
    document.getElementById('btn-learning').addEventListener('click', async () => {
        await submitReview('learning');
    });

    document.getElementById('btn-mastered').addEventListener('click', async () => {
        await submitReview('mastered');
    });

    async function submitReview(status) {
        if (!currentCardId) return;

        try {
            await apiRequest(`/api/cards/${encodeURIComponent(currentCardId)}/review`, {
                method: 'POST',
                body: JSON.stringify({ status }),
            });

            showToast('复习进度已更新', 'success');
            document.getElementById('review-modal').style.display = 'none';
            await Promise.all([loadStats(), loadCards()]);
        } catch (error) {
            if (error.message.includes('expired')) {
                showToast('卡片已过期，无法复习', 'error');
            } else {
                showToast('更新失败: ' + error.message, 'error');
            }
        }
    }

    // Initialize
    async function init() {
        await Promise.all([
            loadStats(),
            loadDocuments(),
            loadCourses(),
            loadCards(),
        ]);
    }

    // Start the app
    init();
})();
