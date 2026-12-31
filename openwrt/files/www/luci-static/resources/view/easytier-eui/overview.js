'use strict';
'require view';
'require uci';

/* LuCI 菜单入口：把 EasyTier-EUI 面板「嵌」在 LuCI 右侧内容区里，不跳出 OpenWrt 后台。
 * 面板端口取自 /etc/config/easytier-eui 的 main.port，默认 15666。
 * 面板本身不发 X-Frame-Options / CSP，因此可以正常被 iframe 内嵌。
 *
 * 高度不用 100vh（手机浏览器地址栏、iOS Safari 的 100vh 都不准），
 * 改成用 JS 量当前视口算像素高度，并在 resize / 旋转屏幕时重算，
 * 这样电脑和手机上都能铺满内容区。加载失败时给出提示和直连按钮。 */
return view.extend({
	load: function () {
		return uci.load('easytier-eui').then(function () {
			return uci.get('easytier-eui', 'main', 'port') || '15666';
		}).catch(function () {
			return '15666';
		});
	},

	render: function (port) {
		var proto = window.location.protocol;
		var base = proto + '//' + window.location.hostname + ':' + port + '/';
		var narrow = (window.innerWidth || document.documentElement.clientWidth || 0) < 780;

		var loaded = false;
		var frame = E('iframe', {
			src: base,
			frameborder: '0',
			style: 'display:block;width:100%;border:0;background:#fff;min-height:320px'
		});

		var tip = E('div', {
			style: 'padding:24px 16px;text-align:center;line-height:1.8;font-size:14px;display:none'
		}, [
			E('div', { style: 'font-weight:600;margin-bottom:8px' }, _('面板没能在页面内加载')),
			E('div', { style: 'opacity:.75;margin-bottom:12px' },
				_('可能是浏览器拦截了内嵌页面；点下面的按钮可以直接打开面板。')),
			E('a', {
				href: base, target: '_blank', rel: 'noopener',
				class: 'btn cbi-button cbi-button-apply'
			}, _('打开 EasyTier 面板'))
		]);

		var wrap = E('div', { style: 'margin:' + (narrow ? '0 0 0 0' : '-16px -16px 0 -16px') + ';width:100%' }, [
			frame,
			tip,
			E('div', { style: 'padding:6px 4px;text-align:right;font-size:12px;opacity:.7' }, [
				E('a', { href: base, target: '_blank', rel: 'noopener' }, _('在新窗口打开面板'))
			])
		]);

		function fit() {
			var vh = window.innerHeight || document.documentElement.clientHeight || 600;
			var top = wrap.getBoundingClientRect().top;
			if (!top || top < 0)
				top = 0;
			/* 留出底部提示行和少量空隙 */
			var h = Math.round(vh - top - 34);
			if (h < 320)
				h = 320;
			frame.style.height = h + 'px';
		}

		frame.addEventListener('load', function () {
			loaded = true;
			tip.style.display = 'none';
			frame.style.display = 'block';
			fit();
		});

		if (proto === 'https:') {
			/* 后台用 https，浏览器会拦掉 http 的 iframe（混合内容），直接给提示 */
			frame.style.display = 'none';
			tip.style.display = 'block';
			tip.firstChild.textContent = _('当前后台是 https，浏览器会拦截 http 的面板内嵌');
		}
		else {
			/* 兜底：3 秒还没 load 出来就给出提示 */
			window.setTimeout(function () {
				if (!loaded) {
					tip.style.display = 'block';
					frame.style.opacity = '0.2';
					frame.style.height = '120px';
				}
			}, 3000);
		}

		window.addEventListener('resize', fit);
		window.addEventListener('orientationchange', function () {
			window.setTimeout(fit, 250);
		});
		window.setTimeout(fit, 30);
		window.setTimeout(fit, 400);

		return wrap;
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
