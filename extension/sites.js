// 站点列表的写法解析，网页脚本和设置页共用。
// 一行可以是域名、整个网址、*.域名、带端口、中文域名，也可以用空格或逗号隔开写几个，# 后面是备注。
globalThis.livetransSites = {
  // 一行 → 能识别出的域名
  hosts(line) {
    return line.replace(/#.*$/, '').split(/[\s,，;；、]+/).map((s) => {
      s = s.replace(/^[a-z*][a-z0-9+.*-]*:\/\//i, '').replace(/^\*?\./, '');
      try {
        return s && new URL('http://' + s).hostname.replace(/\.$/, '');
      } catch {
        return '';
      }
    }).filter(Boolean);
  },
  // host 是列表里的站点或其子域名
  includes(list, host) {
    host = host.replace(/\.$/, '');
    return (list || []).flatMap(this.hosts).some((s) => host === s || host.endsWith('.' + s));
  },
  // 这一行写了内容，但认不出完整域名（起不了作用，要提醒用户）
  invalid(line) {
    return !!line.replace(/#.*$/, '').trim() && !this.hosts(line).some((h) => /[.\]]|^localhost$/.test(h));
  },
};
