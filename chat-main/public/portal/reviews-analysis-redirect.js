const params = new URLSearchParams(location.search);
params.set('reviews', '1');
params.set('reviewTab', 'analysis');
location.replace('/?' + params);
