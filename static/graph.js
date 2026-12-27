/* Interactive D3.js v7 Entity-Link Forensic Graph Renderer for LivGuard XAI */
(function () {
  const NODE_STYLES = {
    account: { fill: '#0ea5e9', stroke: '#7dd3fc', r: 19, shape: 'circle', tag: 'ACC' },
    phone: { fill: '#8b5cf6', stroke: '#c4b5fd', r: 14, shape: 'circle', tag: 'PH' },
    device: { fill: '#ec4899', stroke: '#f9a8d4', r: 14, shape: 'circle', tag: 'DEV' },
    address: { fill: '#f59e0b', stroke: '#fcd34d', r: 14, shape: 'circle', tag: 'ADR' },
    card: { fill: '#14b8a6', stroke: '#5eead4', r: 13, shape: 'circle', tag: 'CRD' },
    receipt: { fill: '#64748b', stroke: '#cbd5e1', r: 15, shape: 'circle', tag: 'RCP' },
    merchant: { fill: '#4f46e5', stroke: '#a5b4fc', r: 16, shape: 'rect', tag: 'MER' },
  };

  let activeSimulation = null;
  let activeZoom = null;
  let activeSvg = null;
  let activeZoomGroup = null;

  function shortLabel(node) {
    const raw = (node.label || node.id || '').split('\n')[0];
    if (node.node_type === 'address') {
      return raw.length > 20 ? raw.slice(0, 19) + '…' : raw;
    }
    if (node.node_type === 'receipt') {
      return raw.replace('RCPT-HASH-', '');
    }
    return raw.length > 22 ? raw.slice(0, 21) + '…' : raw;
  }

  function edgeStyle(edge) {
    if (edge.edge_type === 'receipt_collision') {
      return { color: '#fb7185', width: 2.6, dash: '6,4', cls: 'edge-collision', opacity: 0.95 };
    }
    if (edge.suspicious && edge.edge_type === 'shared_identity') {
      return { color: '#f97316', width: 2.0, dash: '5,4', cls: 'edge-collision', opacity: 0.85 };
    }
    if (edge.edge_type === 'household_link') {
      return { color: '#34d399', width: 2.4, dash: null, cls: '', opacity: 0.92 };
    }
    if (edge.edge_type === 'pos_link') {
      return {
        color: edge.suspicious ? '#fbbf24' : '#60a5fa',
        width: 1.6,
        dash: edge.suspicious ? '4,3' : null,
        cls: '',
        opacity: 0.72,
      };
    }
    return { color: '#475569', width: 1.25, dash: null, cls: '', opacity: 0.62 };
  }

  window.resetEntityGraphZoom = function () {
    if (activeSvg && activeZoom) {
      activeSvg.transition().duration(350).call(activeZoom.transform, d3.zoomIdentity);
    }
  };

  window.renderEntityGraph = function (svgSelector, tooltipSelector, graphPayload) {
    const svgEl = document.querySelector(svgSelector);
    const tooltipEl = document.querySelector(tooltipSelector);
    if (!svgEl || !graphPayload || typeof d3 === 'undefined') return;

    if (activeSimulation) {
      activeSimulation.stop();
      activeSimulation = null;
    }

    const rect = svgEl.getBoundingClientRect();
    const width = Math.max(rect.width || 560, 320);
    const height = Math.max(rect.height || 320, 260);

    const svg = d3.select(svgEl);
    svg.selectAll('*').remove();
    svg.attr('viewBox', `0 0 ${width} ${height}`);

    // Subtle grid backdrop inside SVG
    const defs = svg.append('defs');
    const pattern = defs.append('pattern')
      .attr('id', 'grid-dots')
      .attr('width', 24)
      .attr('height', 24)
      .attr('patternUnits', 'userSpaceOnUse');
    pattern.append('circle').attr('cx', 12).attr('cy', 12).attr('r', 0.8).attr('fill', '#1e293b');
    svg.append('rect').attr('width', width).attr('height', height).attr('fill', 'url(#grid-dots)');

    // Clone data so D3 mutations never corrupt app state
    const nodes = (graphPayload.nodes || []).map((n) => ({ ...n }));
    const edges = (graphPayload.edges || []).map((e) => ({ ...e }));

    const degreeMap = {};
    edges.forEach((e) => {
      degreeMap[e.source] = (degreeMap[e.source] || 0) + 1;
      degreeMap[e.target] = (degreeMap[e.target] || 0) + 1;
    });

    const zoomLayer = svg.append('g');
    const zoom = d3.zoom()
      .scaleExtent([0.45, 2.8])
      .on('zoom', (event) => {
        zoomLayer.attr('transform', event.transform);
      });
    svg.call(zoom);
    activeSvg = svg;
    activeZoom = zoom;
    activeZoomGroup = zoomLayer;

    // Edges
    const linkSel = zoomLayer.append('g')
      .selectAll('line')
      .data(edges)
      .join('line')
      .attr('stroke', (d) => edgeStyle(d).color)
      .attr('stroke-width', (d) => edgeStyle(d).width)
      .attr('stroke-opacity', (d) => edgeStyle(d).opacity)
      .attr('stroke-dasharray', (d) => edgeStyle(d).dash || null)
      .attr('class', (d) => edgeStyle(d).cls);

    // Edge micro-labels for collisions, household links, and POS missing
    const edgeLabelSel = zoomLayer.append('g')
      .selectAll('text')
      .data(edges.filter((e) => e.edge_type === 'receipt_collision' || e.edge_type === 'household_link' || (e.edge_type === 'pos_link' && e.suspicious)))
      .join('text')
      .attr('font-size', '8.5px')
      .attr('font-family', 'JetBrains Mono, monospace')
      .attr('fill', (d) => (d.edge_type === 'receipt_collision' ? '#fda4af' : d.edge_type === 'household_link' ? '#6ee7b7' : '#fcd34d'))
      .attr('text-anchor', 'middle')
      .attr('dy', -4)
      .attr('pointer-events', 'none')
      .text((d) => d.label);

    // Nodes group
    const nodeSel = zoomLayer.append('g')
      .selectAll('g')
      .data(nodes)
      .join('g')
      .style('cursor', 'pointer')
      .call(
        d3.drag()
          .on('start', (event, d) => {
            if (!event.active) simulation.alphaTarget(0.3).restart();
            d.fx = d.x;
            d.fy = d.y;
          })
          .on('drag', (event, d) => {
            d.fx = event.x;
            d.fy = event.y;
          })
          .on('end', (event, d) => {
            if (!event.active) simulation.alphaTarget(0);
            d.fx = null;
            d.fy = null;
          })
      );

    // Outer highlight ring for focal account or receipt collision
    nodeSel.filter((d) => d.highlight)
      .append('circle')
      .attr('r', (d) => (NODE_STYLES[d.node_type]?.r || 14) + 6)
      .attr('fill', 'none')
      .attr('stroke', (d) => (d.node_type === 'receipt' ? '#fb7185' : '#f8fafc'))
      .attr('stroke-width', 2)
      .attr('stroke-dasharray', (d) => (d.node_type === 'receipt' ? '3,3' : null))
      .attr('opacity', 0.85);

    // Node shape
    nodeSel.each(function (d) {
      const g = d3.select(this);
      const st = NODE_STYLES[d.node_type] || NODE_STYLES.receipt;
      const isCollisionReceipt = d.node_type === 'receipt' && d.cluster_role === 'collision';
      const fill = isCollisionReceipt ? '#e11d48' : st.fill;
      const stroke = isCollisionReceipt ? '#fecdd3' : st.stroke;

      if (st.shape === 'rect') {
        const s = st.r * 1.75;
        g.append('rect')
          .attr('x', -s / 2)
          .attr('y', -s / 2)
          .attr('width', s)
          .attr('height', s)
          .attr('rx', 6)
          .attr('fill', fill)
          .attr('fill-opacity', 0.9)
          .attr('stroke', stroke)
          .attr('stroke-width', 1.8);
      } else {
        g.append('circle')
          .attr('r', st.r)
          .attr('fill', fill)
          .attr('fill-opacity', 0.9)
          .attr('stroke', stroke)
          .attr('stroke-width', d.highlight ? 2.4 : 1.6);
      }

      g.append('text')
        .attr('text-anchor', 'middle')
        .attr('dy', 3.5)
        .attr('font-size', '8px')
        .attr('font-weight', '700')
        .attr('font-family', 'JetBrains Mono, monospace')
        .attr('fill', '#0f172a')
        .attr('pointer-events', 'none')
        .text(st.tag);
    });

    // Node text label below
    nodeSel.append('text')
      .attr('text-anchor', 'middle')
      .attr('dy', (d) => (NODE_STYLES[d.node_type]?.r || 14) + 12)
      .attr('font-size', '9.5px')
      .attr('font-weight', (d) => (d.highlight ? '700' : '500'))
      .attr('fill', (d) => (d.node_type === 'receipt' && d.cluster_role === 'collision' ? '#fecdd3' : '#e2e8f0'))
      .attr('pointer-events', 'none')
      .text((d) => shortLabel(d));

    // Rich hover tooltip
    nodeSel
      .on('mouseenter', (event, d) => {
        if (!tooltipEl) return;
        const containerRect = svgEl.parentElement.getBoundingClientRect();
        const role = d.cluster_role ? d.cluster_role.replace(/_/g, ' ') : d.node_type;
        const degree = degreeMap[d.id] || 0;
        tooltipEl.innerHTML = '';
        const title = document.createElement('div');
        title.className = 'font-mono font-bold text-white text-[11px]';
        title.textContent = (d.label || d.id).replace(/\n/g, ' ');
        const meta = document.createElement('div');
        meta.className = 'text-slate-400 text-[10px] mt-0.5 capitalize';
        meta.textContent = `Type: ${d.node_type} • Role: ${role} • Links: ${degree}`;
        const idLine = document.createElement('div');
        idLine.className = 'font-mono text-slate-500 text-[9.5px] mt-0.5 break-all';
        idLine.textContent = `ID: ${d.id}`;
        tooltipEl.appendChild(title);
        tooltipEl.appendChild(meta);
        tooltipEl.appendChild(idLine);

        const relX = Math.min(Math.max(event.clientX - containerRect.left + 14, 8), containerRect.width - 250);
        const relY = Math.min(Math.max(event.clientY - containerRect.top - 10, 8), containerRect.height - 90);
        tooltipEl.style.left = `${relX}px`;
        tooltipEl.style.top = `${relY}px`;
        tooltipEl.style.opacity = '1';
      })
      .on('mousemove', (event) => {
        if (!tooltipEl) return;
        const containerRect = svgEl.parentElement.getBoundingClientRect();
        const relX = Math.min(Math.max(event.clientX - containerRect.left + 14, 8), containerRect.width - 250);
        const relY = Math.min(Math.max(event.clientY - containerRect.top - 10, 8), containerRect.height - 90);
        tooltipEl.style.left = `${relX}px`;
        tooltipEl.style.top = `${relY}px`;
      })
      .on('mouseleave', () => {
        if (tooltipEl) tooltipEl.style.opacity = '0';
      });

    // Force simulation tuned for crisp readable separation
    const isLarge = nodes.length > 16;
    const simulation = d3.forceSimulation(nodes)
      .force(
        'link',
        d3.forceLink(edges)
          .id((d) => d.id)
          .distance((d) => {
            if (d.edge_type === 'receipt_collision') return 82;
            if (d.edge_type === 'household_link') return 72;
            if (d.edge_type === 'pos_link') return 68;
            return isLarge ? 60 : 66;
          })
          .strength((d) => (d.edge_type === 'receipt_collision' || d.edge_type === 'household_link' ? 0.8 : 0.45))
      )
      .force('charge', d3.forceManyBody().strength(isLarge ? -260 : -340))
      .force('center', d3.forceCenter(width / 2, height / 2 - 8))
      .force('collision', d3.forceCollide().radius((d) => (NODE_STYLES[d.node_type]?.r || 14) + 18));

    simulation.on('tick', () => {
      linkSel
        .attr('x1', (d) => d.source.x)
        .attr('y1', (d) => d.source.y)
        .attr('x2', (d) => d.target.x)
        .attr('y2', (d) => d.target.y);

      edgeLabelSel
        .attr('x', (d) => (d.source.x + d.target.x) / 2)
        .attr('y', (d) => (d.source.y + d.target.y) / 2);

      nodeSel.attr('transform', (d) => `translate(${d.x},${d.y})`);
    });

    // Fit nicely into viewport once stabilized
    simulation.on('end', () => {
      try {
        const bbox = zoomLayer.node().getBBox();
        if (bbox.width > 0 && bbox.height > 0) {
          const pad = 44;
          const scale = Math.min(
            (width - pad * 2) / bbox.width,
            (height - pad * 2) / bbox.height,
            1.15
          );
          const tx = width / 2 - scale * (bbox.x + bbox.width / 2);
          const ty = height / 2 - scale * (bbox.y + bbox.height / 2) - 8;
          svg.transition().duration(300).call(
            zoom.transform,
            d3.zoomIdentity.translate(tx, ty).scale(Math.max(scale, 0.5))
          );
        }
      } catch (_) {
        // Ignore empty bbox edge case
      }
    });

    activeSimulation = simulation;
  };
})();
